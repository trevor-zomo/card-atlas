/* SPDX-License-Identifier: GPL-2.0-only
 * Included at the top of epsonds-cmd.c. Keep what the scanner answers during
 * a card pass: every 64-byte reply header and the short data of STAT and
 * RESA. Pixels are never copied. INFO, with the serial number, is excluded.
 * Static, because CAN and FIN are only answered while sane_close is freeing
 * the handle. One process holds one scanner. */
static struct {
	unsigned char data[16384];
	int used;
	SANE_Bool lost;
} card_replies;

/* A record is its kind (H header, D data), a two-byte size and the bytes. */
static void
card_record(const epsonds_scanner *s, char kind, const void *bytes, unsigned int size)
{
	unsigned char *out = card_replies.data + card_replies.used;
	if (!s->card_mode)
		return;
	if (size > 4096 || card_replies.used + 3 + size > sizeof(card_replies.data)) {
		card_replies.lost = SANE_TRUE;
		return;
	}
	out[0] = kind;
	out[1] = size >> 8;
	out[2] = size & 0xff;
	memcpy(out + 3, bytes, size);
	card_replies.used += 3 + size;
}

/* Hand over the records since the last call and forget them. No I/O. A final
 * empty "!" record says that something did not fit. */
SANE_Int
sane_epsonds_card_replies_v1(unsigned char *out, SANE_Int size)
{
	int used = card_replies.used;
	if (!out || size < used + 3)
		return -1;
	memcpy(out, card_replies.data, used);
	if (card_replies.lost) {
		memcpy(out + used, "!\0", 3);
		used += 3;
	}
	card_replies.used = 0;
	card_replies.lost = SANE_FALSE;
	return used;
}
