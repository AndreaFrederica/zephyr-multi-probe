/* SPDX-License-Identifier: Apache-2.0 */
/* Factory LinkE in RV mode, Windows x86 user DLL or Linux libusb. This companion
 * accepts only framed CMSIS-DAP on its parent pipes. It does not implement
 * WCH flash, option-byte, power, personality or firmware update commands.
 */
#ifdef _WIN32
#include <fcntl.h>
#include <io.h>
#else
#include <signal.h>
#include <unistd.h>
#include "usb_linux.h"
#endif
#include <stdio.h>
#include "wch/rvswd.h"
#include "wch/rvdm.h"
#include "wch/family.h"

const char *probe_id = "WCH-LinkE-RV";
static const struct probe_pins no_pins;
static struct probe_port port = {.pins = &no_pins};
static bool attached;
static uint32_t expected_id;
static int session_error;

#ifdef _WIN32
static HMODULE library;
static int (WINAPI *open_device)(DWORD);
static void (WINAPI *close_device)(DWORD);
static DWORD (WINAPI *set_timeout)(DWORD, DWORD, DWORD);
static DWORD (WINAPI *write_ep)(DWORD, DWORD, uint8_t *, DWORD *);
static DWORD (WINAPI *read_ep)(DWORD, DWORD, uint8_t *, DWORD *);

static bool link_transfer(uint8_t *q, size_t len, uint8_t *r, size_t size)
{
	DWORD n = len;

	if (!write_ep(0, 1, q, &n) || n != len) {
		return false;
	}
	n = size;
	return read_ep(0, 1, r, &n) && n == size;
}

static void link_close(void)
{
	close_device(0);
	FreeLibrary(library);
}

static bool link_open(void)
{
	library = LoadLibraryExW(L"WCHLinkDll.dll", NULL, LOAD_LIBRARY_SEARCH_SYSTEM32);
	if (!library) {
		fprintf(stderr, "The WCH RV driver needs the x86 WCHLinkDll.dll in SysWOW64\n");
		return false;
	}
#define LOAD(member, name) do { \
	FARPROC fn = GetProcAddress(library, name); \
	if (!fn) { fprintf(stderr, "Driver missing %s\n", name); FreeLibrary(library); return false; } \
	memcpy(&member, &fn, sizeof(fn)); \
} while (0)
	LOAD(open_device, "CH375OpenDevice");
	LOAD(close_device, "CH375CloseDevice");
	LOAD(set_timeout, "CH375SetTimeout");
	LOAD(write_ep, "CH375WriteEndP");
	LOAD(read_ep, "CH375ReadEndP");
#undef LOAD
	if (open_device(0) == -1) {
		fprintf(stderr, "Cannot open WCH-LinkE RV device 0\n");
		FreeLibrary(library);
		return false;
	}
	set_timeout(0, 1500, 1500);
	return true;
}
#endif

static uint32_t be32(const uint8_t *v)
{
	return ((uint32_t)v[0] << 24) | ((uint32_t)v[1] << 16) | ((uint32_t)v[2] << 8) | v[3];
}

static bool exchange(uint8_t *q, size_t len, uint8_t *r, size_t size)
{
	return link_transfer(q, len, r, size) && r[0] == 0x82 && r[1] == q[1] && r[2] == size - 3;
}

static bool open_link(void)
{
	uint8_t q[] = {0x81, 0x0d, 1, 1}, r[7];

	if (!link_open()) {
		return false;
	}
	if (!exchange(q, sizeof(q), r, sizeof(r)) || (r[5] != 0x12 && r[5] != 2) || r[6]) {
		fprintf(stderr, "Expected WCH-LinkE in RV mode\n");
		link_close();
		return false;
	}
	fprintf(stderr, "WCH-LinkE RV %u.%u, direct DMI\n", r[3], r[4]);
	return true;
}

void port_release(struct probe_port *p, enum probe_owner owner)
{
	if (p->owner != owner) {
		return;
	}
	if (attached) {
		uint8_t q[] = {0x81, 0x0d, 1, 0xff}, r[4];

		if (!exchange(q, sizeof(q), r, sizeof(r))) {
			fprintf(stderr, "WCH detach failed, check the target state\n");
			session_error = 1;
		}
		attached = false;
	}
	p->owner = PORT_FREE;
	p->mode = PORT_OFF;
	p->error = 0;
}

int port_acquire(struct probe_port *p, enum probe_owner owner, enum probe_mode mode)
{
	uint8_t speed[] = {0x81, 0x0c, 2, 1, 3}, attach[] = {0x81, 0x0d, 1, 2};
	uint8_t reply[8];

	if (mode != PORT_SWD || owner != PORT_USB) {
		return -1;
	}
	if (attached) {
		return p->error;
	}
	p->owner = owner;
	p->mode = mode;
	attached = true;
	if (!exchange(speed, sizeof(speed), reply, 4) || !exchange(attach, sizeof(attach), reply, 8)) {
		fprintf(stderr, "WCH connect failed, check target power and SDI wiring\n");
		goto fail;
	}
	expected_id = be32(reply + 4);
	/* The factory probe implements the single-wire bus itself. Keep the
	 * host bridge limited to the four V003 IDs and the known RVSWD families. */
	if (reply[3] == WCH_V003 && wch_is_v003(expected_id)) {
		attach[3] = 3; /* RedetectChip, as in WCH OpenOCD wlink_init. */
		if (!exchange(attach, sizeof(attach), reply, 4) || reply[3] != 3) {
			fprintf(stderr, "WCH V003 redetection failed\n");
			goto fail;
		}
	} else if (!wch_rv_debug(reply[3]) || reply[3] != wch_rv_family(expected_id)) {
		fprintf(stderr, "Expected V003 SWIO or V203/205/208/303/305/307/317 RVSWD (family %02x, ID %08lx)\n",
			reply[3], (unsigned long)expected_id);
		goto fail;
	}
	return 0;
fail:
	session_error = 1;
	port_release(p, owner);
	return -1;
}

void rvswd_bus_init(struct probe_port *p) { (void)p; }
void rvswd_bus_wake(struct probe_port *p) { (void)p; }

void swd_sequence(struct probe_port *p, unsigned int n, const uint8_t *out, uint8_t *in)
{
	(void)n;
	(void)out;
	(void)in;
	p->error = -1;
}

uint8_t swd_transfer(struct dap_session *d, uint8_t req, uint32_t *word)
{
	(void)req;
	(void)word;
	d->port->error = -1;
	return SWD_ERROR;
}

static uint8_t transaction(struct probe_port *p, uint8_t addr, uint8_t op, uint32_t *value)
{
	uint32_t v = *value;
	uint8_t q[] = {0x81, 8, 6, addr, v >> 24, v >> 16, v >> 8, v, op}, r[9];

	if (!attached || p->error || !exchange(q, sizeof(q), r, sizeof(r)) || r[3] != addr ||
	    r[8] > 3 || r[8] == 1) {
		fprintf(stderr, "WCH DMI transport failed at 0x%02x\n", addr);
		p->error = -1;
		session_error = 1;
		return DMI_FAILED;
	}
	*value = be32(r + 4);
	if (addr == DM_WCH_CHIPID && op == DMI_OP_READ && !r[8] && *value != expected_id) {
		fprintf(stderr, "WCH attach ID differs from DM 0x7f (%08lx vs %08lx)\n",
			(unsigned long)expected_id, (unsigned long)*value);
		p->error = -1;
		session_error = 1;
		return DMI_FAILED;
	}
	return r[8];
}

uint8_t rvswd_bus_write(struct probe_port *p, uint8_t addr, uint32_t value)
{
	return transaction(p, addr, DMI_OP_WRITE, &value);
}

uint8_t rvswd_bus_read(struct probe_port *p, uint8_t addr, uint32_t *value)
{
	*value = 0;
	return transaction(p, addr, DMI_OP_READ, value);
}

static int bridge(void)
{
	struct dap_session d;
	uint8_t header[8], query[512], response[512];
	int rc = 1;

	dap_init(&d, &port, PORT_USB, sizeof(query));
	d.route = ROUTE_RVSWD;
	for (;;) {
		size_t n = fread(header, 1, sizeof(header), stdin);

		if (!n && feof(stdin)) {
			rc = 0;
			break;
		}
		if (n != sizeof(header) || memcmp(header, "DAP", 4) || header[6] != 1 || header[7]) {
			break;
		}
		n = sys_get_le16(header + 4);
		if (!n || n > sizeof(query) || fread(query, 1, n, stdin) != n) {
			break;
		}
		n = dap_execute(&d, query, n, response);
		sys_put_le16(n, header + 4);
		header[6] = 2;
		if (fwrite(header, 1, sizeof(header), stdout) != sizeof(header) ||
		    fwrite(response, 1, n, stdout) != n || fflush(stdout)) {
			break;
		}
	}
	dap_disconnect(&d);
	return rc || session_error;
}

int main(int argc, char **argv)
{
#ifdef _WIN32
	bool terminal = _isatty(_fileno(stdin)) || _isatty(_fileno(stdout));
#else
	bool terminal = isatty(STDIN_FILENO) || isatty(STDOUT_FILENO);
#endif
	if (argc != 2 || strcmp(argv[1], "--stdio") || terminal) {
		fprintf(stderr, "Use probe_openocd.py --target ch32 --wch-link\n");
		return 2;
	}
#ifdef _WIN32
	_setmode(_fileno(stdin), _O_BINARY);
	_setmode(_fileno(stdout), _O_BINARY);
#else
	/* On a broken parent pipe, still send the WCH disconnect request. */
	signal(SIGPIPE, SIG_IGN);
#endif
	if (!open_link()) {
		return 1;
	}
	int rc = bridge();

	link_close();
	return rc;
}
