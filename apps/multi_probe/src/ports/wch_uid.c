/* SPDX-License-Identifier: Apache-2.0 */
/* CH32V30x electronic signature fallback while Zephyr lacks a hwinfo driver. */
#include "probe.h"
#include <hal_ch32fun.h>
#include <string.h>

int probe_board_id(uint8_t *id, size_t size)
{
	uint32_t uid[] = {ESIG->UID0, ESIG->UID1, ESIG->UID2};

	/* Some revisions use the erased value in the last word only. */
	if (!(uid[0] | uid[1]) || (uid[0] & uid[1]) == UINT32_MAX ||
	    (uid[0] == 0xe339e339 && uid[1] == 0xe339e339)) {
		return -ENODATA;
	}
	if (size < sizeof(uid)) {
		return -ENOSPC;
	}
	memcpy(id, uid, sizeof(uid));
	return sizeof(uid);
}
