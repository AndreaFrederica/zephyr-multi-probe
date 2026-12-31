// SPDX-License-Identifier: Apache-2.0
// The generated include contains the original Rust read methods. Only the
// transport, command wrappers and unrelated hardware families are stubbed.
use std::io::{Read, Write};
use std::process::{Child, Command, Stdio};

mod log {
    pub use std::eprintln as warn;
}

#[derive(Debug)]
enum WchLinkError {
    #[allow(dead_code)] // Only constructed by ch32rv on a short read.
    UnexpectedResponse(Vec<u8>),
}
type Result<T, E = WchLinkError> = std::result::Result<T, E>;
const DATA_EP_OUT: u8 = 2;
const DATA_EP_IN: u8 = 0x82;

mod commands {
    pub struct SetReadMemoryRegion {
        pub start_addr: u32,
        pub len: u32,
    }
    pub enum Program {
        ReadMemory,
    }
}

#[derive(Copy, Clone)]
enum Request {
    Region(u32, u32),
    Read,
}
impl Request {
    fn set_read_memory_region(addr: u32, len: u32) -> Self {
        Self::Region(addr, len)
    }
    fn read_memory() -> Self {
        Self::Read
    }
}
impl From<commands::SetReadMemoryRegion> for Request {
    fn from(r: commands::SetReadMemoryRegion) -> Self {
        Self::Region(r.start_addr, r.len)
    }
}
impl From<commands::Program> for Request {
    fn from(_: commands::Program) -> Self {
        Self::Read
    }
}

struct Transport(Child);
impl Transport {
    fn open_data_endpoints(&mut self, tx: u8, rx: u8) -> Result<()> {
        assert_eq!((tx, rx), (DATA_EP_OUT, DATA_EP_IN));
        Ok(())
    }
    fn send(&mut self, req: Request) -> Result<()> {
        let pipe = self.0.stdin.as_mut().unwrap();
        match req {
            Request::Region(addr, len) => {
                pipe.write_all(&[0x81, 3, 8]).unwrap();
                pipe.write_all(&addr.to_be_bytes()).unwrap();
                pipe.write_all(&len.to_be_bytes()).unwrap();
            }
            Request::Read => pipe.write_all(&[0x81, 2, 1, 12]).unwrap(),
        }
        Ok(())
    }
    fn read_data(&mut self, out: &mut [u8], _: ()) -> Result<usize> {
        let n = out.len().min(64);
        self.0
            .stdout
            .as_mut()
            .unwrap()
            .read_exact(&mut out[..n])
            .unwrap();
        Ok(n)
    }
}

struct Info;
impl Info {
    fn needs_dmi_read(&self, _: u8, _: u32) -> bool {
        false
    }
}
struct Probe<'a> {
    info: Info,
    wire: &'a mut Transport,
}
impl Probe<'_> {
    fn send_command(&mut self, cmd: impl Into<Request>) -> Result<()> {
        self.wire.send(cmd.into())
    }
    fn read_data(&mut self, len: usize) -> Result<Vec<u8>> {
        let mut bytes = vec![0; len];
        for block in bytes.chunks_mut(64) {
            assert_eq!(self.wire.read_data(block, ())?, block.len());
        }
        Ok(bytes)
    }
}
struct Wlink<'a> {
    probe: Probe<'a>,
    chip_family: u8,
}
impl Wlink<'_> {
    fn read_ch570_code(&self, _: u32, _: u32) -> Result<Vec<u8>> {
        unreachable!()
    }
}
struct Ch32rv<'a> {
    iface: &'a mut Transport,
    timeout: (),
}
impl Ch32rv<'_> {
    fn command(&mut self, req: &Request) -> Result<()> {
        self.iface.send(*req)
    }
}
include!("readers.inc");

fn main() {
    let mut wire = Transport(
        Command::new(std::env::args_os().nth(1).unwrap())
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .spawn()
            .unwrap(),
    );
    let memory: Vec<u8> = (0..32768).map(|i| (i * 37 + i / 7 + 11) as u8).collect();
    let mut cases = 0;
    for base in [0u32, 0x0800_0000] {
        for start in [0usize, 1, 2, 3, 63, 255] {
            for len in [
                1usize, 2, 3, 4, 17, 60, 63, 64, 65, 127, 128, 255, 256, 620, 1025, 4097, 16389,
            ] {
                let addr = base + start as u32;
                let mut a = Wlink {
                    probe: Probe {
                        info: Info,
                        wire: &mut wire,
                    },
                    chip_family: 6,
                };
                let bytes = a.read_memory(addr, len as u32).unwrap();
                assert_eq!(bytes, memory[start..start + len.next_multiple_of(4)]);
                let mut b = Ch32rv {
                    iface: &mut wire,
                    timeout: (),
                };
                let bytes = b.read_mem(addr, len as u32).unwrap();
                assert_eq!(bytes, memory[start..start + len]);
                cases += 1;
            }
        }
    }
    assert!(wire.0.wait().unwrap().success());
    assert_eq!(cases, 204);
    println!("PASS ReadMemory wlink and ch32rv, {cases} cases each, aliases, unaligned, 64-byte packets and 16 KiB windows");
}
