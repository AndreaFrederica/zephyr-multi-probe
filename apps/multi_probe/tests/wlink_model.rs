// SPDX-License-Identifier: Apache-2.0
// Compiled beside wlink's own probe, command and session implementations.
// Only the Zephyr test socket is used. This never enumerates native USB.
use std::io::{Read, Write};
use std::net::{Ipv4Addr, TcpStream};
use std::time::Duration;
use usb_device::USBDeviceBackend;

#[derive(Debug)]
struct Model(TcpStream);

impl Model {
    fn ask(&mut self, op: &[u8; 4], bytes: &[u8]) -> Vec<u8> {
        assert!((1..=512).contains(&bytes.len()));
        let mut msg = op.to_vec();
        msg.extend_from_slice(&(bytes.len() as u16).to_le_bytes());
        msg.extend_from_slice(&[1, 0]);
        msg.extend_from_slice(bytes);
        self.0.write_all(&msg).unwrap();
        let mut header = [0; 8];
        self.0.read_exact(&mut header).unwrap();
        assert_eq!(&header[..4], op);
        assert_eq!(&header[6..], &[2, 0]);
        let n = usize::from(u16::from_le_bytes([header[4], header[5]]));
        assert!(n <= 512);
        let mut data = vec![0; n];
        self.0.read_exact(&mut data).unwrap();
        data
    }

    fn snapshot(&mut self, first: &[u8]) {
        let mut expect = first.to_vec();
        expect.resize(480 * 1024, 0x5a);
        for (index, part) in expect.chunks(512).enumerate() {
            let mut req = ((index * 512) as u32).to_le_bytes().to_vec();
            req.extend_from_slice(&512_u16.to_le_bytes());
            assert_eq!(self.ask(b"MEM\0", &req), part, "snapshot chunk {index}");
        }
    }
}

impl USBDeviceBackend for Model {
    fn open_nth(_: u16, _: u16, _: usize) -> Result<Box<dyn USBDeviceBackend>> {
        unreachable!("no physical USB backend")
    }

    fn write_endpoint(&mut self, ep: u8, data: &[u8]) -> Result<()> {
        assert!(matches!(ep, 1 | 2));
        if ep == 1 && data.starts_with(&[0x81, 6]) {
            // Only allow queries, even with the isolated virtual target.
            assert!(matches!(data, [0x81, 6, 1, 1 | 4]));
        }
        for part in data.chunks(64) {
            assert!(self.ask(&[b'U', b'S', b'B', ep], part).is_empty());
        }
        Ok(())
    }

    fn read_endpoint(&mut self, ep: u8, buf: &mut [u8]) -> Result<usize> {
        assert!(matches!(ep, 0x81 | 0x82));
        let data = self.ask(&[b'U', b'S', b'B', ep], &[0]);
        assert!(!data.is_empty() && data.len() <= buf.len());
        buf[..data.len()].copy_from_slice(&data);
        Ok(data.len())
    }
}

fn main() -> Result<()> {
    let port: u16 = std::env::args().nth(1).unwrap().parse().unwrap();
    let socket = TcpStream::connect((Ipv4Addr::LOCALHOST, port)).unwrap();
    socket.set_nodelay(true).unwrap();
    socket
        .set_read_timeout(Some(Duration::from_secs(120)))
        .unwrap();
    let mut model = Model(socket);
    assert_eq!(&model.ask(b"DESC", &[0])[8..12], &[0x86, 0x1a, 0x10, 0x80]);
    use RiscvChip::*;
    for (id, family, capacity) in [
        (0x30300514_u32, CH32V30X, 256),
        (0x30520518, CH32V30X, 128),
        (0x30700518, CH32V30X, 256),
        (0x3170b518, CH32V317, 256),
        (0x20310510, CH32V20X, 64),
        (0x2081051c, CH32V20X, 128),
        (0x20500510, CH32V205, 256),
        (0x20510510, CH32V205, 256),
        (0x20520510, CH32V205, 256),
        (0x20540510, CH32V205, 256),
        (0x00300500, CH32V003, 16),
        (0x00310510, CH32V003, 16),
        (0x00320520, CH32V003, 16),
        (0x003305f0, CH32V003, 16),
    ] {
        let wire = if family == CH32V003 { "swio" } else { "rvswd" };
        assert_eq!(
            model.ask(b"CDC\0", format!("wire {wire}\n").as_bytes()),
            format!("OK wire={wire}\r\n").as_bytes()
        );
        assert!(model.ask(b"RVCP", &id.to_le_bytes()).is_empty());
        model.snapshot(&[]);
        let mut probe = WchLink {
            device: Box::new(Model(model.0.try_clone().unwrap())),
            info: Default::default(),
        };
        assert_eq!(probe.probe_info()?.display_version(), (3, 6));
        let mut session =
            operations::ProbeSession::attach(probe, Some(family), commands::Speed::High)?;
        let sig = session.probe.send_command(commands::GetChipInfo {
            family_byte: family as u8,
        })?;
        assert_eq!(sig.flash_size_kb, capacity);
        let start = 0x0800_0000;
        let len = 620;
        let data: Vec<u8> = (0..len)
            .map(|i| ((i * 37 + i / 7 + 11) & 255) as u8)
            .collect();
        session.write_flash(&data, start)?;
        model.snapshot(&data);
        let result = session.read_memory(start, len)?;
        eprintln!(
            "{id:08x} snapshot OK, wlink {:02x?}, expected {:02x?}",
            &result[..8],
            &data[..8]
        );
        assert_eq!(
            result.iter().zip(&data).position(|(got, want)| got != want),
            None
        );
        assert_eq!(result.len(), data.len());
        let last = session.read_memory(start + 60, 69)?;
        assert_eq!(last, data[60..132]);
        session.soft_reset()?;
        session.detach_chip()?;
        assert_eq!(model.ask(b"RVST", &[0]), [0; 4]);
        model.snapshot(&data);
        println!(
            "PASS wlink {id:08x} {wire} {len} bytes, read, reset, detach, backing memory matched"
        );
    }
    Ok(())
}
