/* SPDX-License-Identifier: Apache-2.0 */
#include "dap.h"

/* SWD is LSB first. Data changes on falling edges and is sampled before the
 * rising edge. A high SWCLK can be stretched by interrupts (notably UART RX).
 */
static bool cycle(struct probe_port *p, bool bit)
{
	port_clk(p, false);
	if (p->driving) {
		port_dio(p, bit);
	}
	port_half(p);
	bool sampled = !p->driving && port_get(p, &p->pins->dio);

	port_clk(p, true);
	port_half(p);
	return sampled;
}

static void send_bits(struct probe_port *p, uint32_t data, unsigned int count)
{
	while (count--) {
		cycle(p, data & 1U);
		data >>= 1;
	}
}

static uint32_t read_bits(struct probe_port *p, unsigned int count)
{
	uint32_t data = 0;

	for (unsigned int i = 0; i < count; ++i) {
		data |= (uint32_t)cycle(p, false) << i;
	}
	return data;
}

void swd_sequence(struct probe_port *p, unsigned int count, const uint8_t *out, uint8_t *in)
{
	port_direction(p, out != NULL);
	for (unsigned int i = 0; count; ++i) {
		unsigned int bits = MIN(count, 8U);

		if (out) {
			send_bits(p, out[i], bits);
		} else {
			in[i] = read_bits(p, bits);
		}
		count -= bits;
	}
}

static unsigned int parity(uint32_t word)
{
	return __builtin_parity(word);
}

static uint8_t transaction(struct dap_session *d, uint8_t req, uint32_t *word)
{
	struct probe_port *p = d->port;
	bool read = req & SWD_READ;

	req &= 0x0f;
	port_direction(p, true);
	send_bits(p, 0x81U | (req << 1) | (parity(req) << 5), 8);
	port_direction(p, false);
	read_bits(p, d->turnaround);
	uint8_t ack = read_bits(p, 3);

	/* TARGETSEL in a multidrop activation sequence has no ACK phase driver. */
	if (req == 0x0c) {
		ack = SWD_OK;
	}
	bool data = ack == SWD_OK || (d->data_phase && (ack == SWD_WAIT || ack == SWD_FAULT));

	if (data && read) {
		uint32_t value = read_bits(p, 32);
		uint32_t check = read_bits(p, 1);

		if (ack == SWD_OK) {
			if (parity(value) != check) {
				ack = SWD_ERROR;
			} else {
				*word = value;
			}
		}
	} else if (!data && ack != SWD_WAIT && ack != SWD_FAULT) {
		/* Invalid ACK: let a possible target data phase finish. */
		read_bits(p, 32);
		read_bits(p, 1);
		ack = SWD_NO_ACK;
	}
	read_bits(p, d->turnaround);
	port_direction(p, true);
	if (data && !read) {
		uint32_t value = ack == SWD_OK ? *word : 0;

		send_bits(p, value, 32);
		send_bits(p, parity(value), 1);
	}
	if (ack == SWD_OK) {
		send_bits(p, 0, d->idle);
	}
	port_dio(p, true);
	return p->error ? SWD_ERROR : ack;
}

uint8_t swd_transfer(struct dap_session *d, uint8_t req, uint32_t *word)
{
	uint8_t ack = SWD_WAIT;

	for (unsigned int i = 0; i <= d->retries; ++i) {
		if (port_check(d->port)) {
			return SWD_ERROR;
		}
		if (k_uptime_get_32() - d->started > 500U) {
			break;
		}
		ack = transaction(d, req, word);
		if (ack != SWD_WAIT) {
			break;
		}
	}
	return ack;
}
