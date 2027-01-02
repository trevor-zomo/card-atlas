/* SPDX-License-Identifier: GPL-2.0-only
 * Included at the top of epsonds-cmd.c. Keep what the scanner answers during
 * a card pass or a full check: every 64-byte reply header and the data of
 * status, settings and capability replies. Pixels are never copied and the
 * serial number is blanked. Static, because CAN and FIN are only answered
 * while sane_close is freeing the handle. One process holds one scanner. */
static struct {
	unsigned char data[65536];
	int used;
	SANE_Bool lost, listen;
} card_replies;

/* A record is its kind (H header, D data), a two-byte size and the bytes. */
static void
card_record(const epsonds_scanner *s, char kind, const void *bytes, unsigned int size)
{
	unsigned char *out = card_replies.data + card_replies.used;
	SANE_Bool serial = SANE_FALSE;
	if (!s->card_mode && !card_replies.listen)
		return;
	if (card_replies.used + 3 + size > sizeof(card_replies.data)) {
		card_replies.lost = SANE_TRUE;
		return;
	}
	out[0] = kind;
	out[1] = size >> 8;
	out[2] = size & 0xff;
	out += 3;
	memcpy(out, bytes, size);
	/* Keep the field's name so that the rest of INFO stays readable. */
	for (unsigned int i = 0; i < size; ++i) {
		if (out[i] == '#') {
			serial = size - i >= 4 && !memcmp(out + i, "#S/N", 4);
			i += serial ? 3 : 0;
		} else if (serial)
			out[i] = '*';
	}
	card_replies.used += 3 + size;
}

/* Also keep the replies outside a pass. Call before sane_open for a check. */
void
sane_epsonds_card_listen_v1(void)
{
	card_replies.listen = SANE_TRUE;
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
