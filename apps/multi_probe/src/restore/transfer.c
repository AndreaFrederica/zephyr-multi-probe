/* SPDX-License-Identifier: Apache-2.0 */
/* Two passes, one complete approved release. No host-selected addresses.
 * Store one SHA-256 per page in SRAM. The reset path in the first page
 * is needed until the rest of the new image has passed a flash readback.
 */
#include "worker.h"

struct release {
	uint32_t size;
	uint8_t minor, hash[32];
};

/* ch32-riscv-ug/ch32rv link_firmware.csv, WCH-LinkE with-bootloader ONLY. */
static const struct release releases[] = {
	{114780, 19,
	 "\x7c\xcf\x5e\x9d\xb7\x86\x82\xb4\x97\xde\xc8\x3d\x73\x7b\x91\xe7"
	 "\x44\x79\x44\x00\x4d\xed\xf2\x08\xf2\x7e\x19\x47\xe1\x1e\xcf\x82"},
	{117736, 22,
	 "\x62\xe2\xe3\xa3\x85\x4d\xba\xfd\xfe\xa4\xed\x73\xf5\xa0\x70\x31"
	 "\x4f\x5f\xf8\x17\x4c\x79\x70\x16\xac\x7f\x91\x68\x5a\xd3\xde\x72"},
	{107580, 23,
	 "\x05\x74\xb4\x81\x20\x28\x29\xb5\x49\x8d\x09\xce\xb2\xd9\x57\x90"
	 "\xf2\x1a\x73\x17\x65\xd6\x1b\xda\x27\x0d\x6a\x1a\x56\xa6\xd5\x35"},
	{110892, 24,
	 "\xfe\xd8\x9d\xa4\xd1\x78\xdd\x7b\x3a\xe8\xf5\xd0\xa5\x6e\xd9\x99"
	 "\xdf\x4e\x24\x29\x87\x4d\x02\x37\x80\x27\x1e\x18\x71\x33\x12\x37"},
};

enum phase { IDLE, PREVIEW, READY, WRITING, VERIFIED, COMPLETE, STOPPED };
enum error { OK, PROTOCOL, BOARD, IMAGE, CONSENT, CHECKSUM, FLASH, COMMIT, CLEANUP };
enum operation { BEGIN = 1, CHECK_DATA, ARM, WRITE_DATA, FINISH, REBOOT };

static const struct release *image;
static enum phase phase;
static enum error error;
static bool released;
static uint32_t offset;
static uint8_t hashes[MARK / PAGE][32], digest[32];
static uint8_t prefix[PREFIX], page[PAGE];
static struct sha256 running;

void transfer_reset(void)
{
	/* Do not reuse authorization across a reset or reconfiguration. */
	if (phase != COMPLETE) {
		phase = IDLE;
		error = OK;
		offset = 0;
		image = NULL;
	}
}

static bool interrupted(void)
{
	return get32(code_at(MARK)) == SENTINEL;
}

void get_status(uint8_t out[HID_SIZE])
{
	static const uint8_t id[] = {HID_ID, 'M', 'P', 'R', 1};
	bool down = pressed();

	/* S1 held to enter maintenance cannot also approve programming. */
	if (phase == READY && !down) {
		released = true;
	}

	copy_bytes(out, id, sizeof(id));
	out[5] = phase;
	out[6] = error;
	out[7] = image ? image->minor : 0;
	put32(out + 8, offset);
	put32(out + 12, device_id());
	read_uid(out + 16);
	put32(out + 28, down | (interrupted() << 1) | (board_ok() << 2));
	for (unsigned int i = 0; i < 32; ++i) {
		out[32 + i] = (phase == READY || phase == VERIFIED || phase == COMPLETE) ?
				      digest[i] : 0;
	}
}

static const struct release *select_image(const uint8_t *data, unsigned int n)
{
	uint8_t uid[12];

	read_uid(uid);
	if (n != 45 || !equal_bytes(uid, data, sizeof(uid))) {
		return NULL;
	}
	for (unsigned int i = 0; i < sizeof(releases) / sizeof(releases[0]); ++i) {
		const struct release *r = &releases[i];

		if (r->minor == data[12] && r->size > PREFIX && r->size <= MARK &&
		    equal_bytes(r->hash, data + 13, 32)) {
			return r;
		}
	}
	return NULL;
}

static bool readback(bool committed)
{
	sha_init(&running);
	sha_add(&running, committed ? code_at(0) : prefix, PREFIX);
	sha_add(&running, code_at(PREFIX), image->size - PREFIX);
	sha_done(&running, digest);
	return equal_bytes(image->hash, digest, 32);
}

static enum error save_page(uint32_t start, uint32_t count)
{
	struct sha256 s;
	uint8_t *hash = hashes[start / PAGE];

	sha_init(&s);
	sha_add(&s, page, count);
	sha_done(&s, digest);
	if (phase == PREVIEW) {
		copy_bytes(hash, digest, 32);
		sha_add(&running, page, count);
		return OK;
	}
	if (!equal_bytes(hash, digest, 32)) {
		return CHECKSUM;
	}
	if (start < PREFIX) {
		copy_bytes(prefix + start, page, PAGE);
		return OK;
	}
	if (start == PREFIX && !interrupted()) {
		uint8_t marker[PAGE];

		for (unsigned int i = 0; i < PAGE; i += 4) {
			put32(marker + i, SENTINEL);
		}
		if (!page_replace(MARK, marker)) {
			return FLASH;
		}
	}
	if (!interrupted()) {
		return FLASH;
	}
	for (unsigned int i = count; i < PAGE; ++i) {
		page[i] = 0xff;
	}
	return page_replace(start, page) ? OK : FLASH;
}

static enum error consume(const uint8_t *data, uint32_t n)
{
	uint32_t fill = offset % PAGE, left = image->size - offset;
	uint32_t want = left < PAGE - fill ? left : PAGE - fill;

	if (!n || n != (want > HID_SIZE - 8 ? HID_SIZE - 8 : want)) {
		return PROTOCOL;
	}
	if (phase == WRITING && !offset && pressed()) {
		return CONSENT; /* release before accepting the first write packet */
	}
	copy_bytes(page + fill, data, n);
	offset += n;
	if (offset % PAGE && offset != image->size) {
		return OK;
	}
	enum error err = save_page(offset - n - fill, n + fill);

	if (err || offset != image->size) {
		return err;
	}
	if (phase == PREVIEW) {
		sha_done(&running, digest);
		if (!equal_bytes(digest, image->hash, 32)) {
			return CHECKSUM;
		}
		released = false;
		phase = READY;
	} else {
		if (!readback(false)) {
			return CHECKSUM;
		}
		phase = VERIFIED;
	}
	return OK;
}

static enum error finish(void)
{
	if (!interrupted() || !readback(false)) {
		return CHECKSUM;
	}
	/* Critical window: after the first erase here a lost supply can
	 * require an external programmer until this one page is valid. */
	if (!page_replace(0, prefix) || !readback(true)) {
		return COMMIT;
	}
	/* All code, data and the stack now live in SRAM. Remove our marker,
	 * worker and remaining code. Never touch the final reserved KiB. */
	for (uint32_t pos = (image->size + PAGE - 1) & ~(PAGE - 1); pos < LIMIT; pos += PAGE) {
		if (!page_replace(pos, NULL)) {
			return CLEANUP;
		}
	}
	if (!readback(true)) {
		return COMMIT;
	}
	phase = COMPLETE;
	return OK;
}

static enum error dispatch(uint8_t op, uint32_t pos, const uint8_t *data, uint8_t n)
{
	if (!board_ok()) {
		return BOARD;
	}
	if (op == BEGIN && phase != COMPLETE && !pos) {
		image = select_image(data, n);
		if (!image) {
			return IMAGE;
		}
		offset = 0;
		sha_init(&running);
		phase = PREVIEW;
		return OK;
	}
	if (!image || pos != offset) {
		return PROTOCOL;
	}
	if (op == CHECK_DATA || op == WRITE_DATA) {
		if ((op == CHECK_DATA && phase != PREVIEW) || (op == WRITE_DATA && phase != WRITING)) {
			return PROTOCOL;
		}
		return consume(data, n);
	}
	if (op != ARM && op != FINISH && op != REBOOT) {
		return PROTOCOL;
	}
	if (select_image(data, n) != image) {
		return IMAGE;
	}
	if (op == ARM && phase == READY) {
		if (!released || !pressed()) {
			return CONSENT;
		}
		offset = 0;
		phase = WRITING;
		return OK;
	}
	if (op == FINISH && phase == VERIFIED) {
		return finish();
	}
	return op == REBOOT && phase == COMPLETE ? OK : PROTOCOL;
}

bool handle_request(const uint8_t in[HID_SIZE])
{
	uint8_t n = in[2];
	bool valid = in[0] == HID_ID && in[3] == 1 && n <= HID_SIZE - 8;

	for (unsigned int i = 8 + n; i < HID_SIZE; ++i) {
		valid &= in[i] == 0;
	}
	error = valid ? dispatch(in[1], get32(in + 4), in + 8, n) : PROTOCOL;
	if (error && phase != COMPLETE) {
		phase = STOPPED;
	}
	return !error && in[1] == REBOOT;
}
