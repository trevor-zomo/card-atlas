/* SPDX-License-Identifier: GPL-2.0-only
 * Private IMG fields in epsonds-cmd.c. Keep association errors pending
 * until the whole reply is consumed. Jam and cancellation take priority. */
static SANE_Status
card_img_field(epsonds_scanner *s, const char *token, int len)
{
	const char *value = token + 3;
	if (!memcmp(token, "typ", 3)) {
		/* Keep epsonds' four-byte type and final A/B convention. The
		 * emulator's IMG and IM0 prefixes are not an exhaustive list. */
		if (len != 4 || (value[3] != 'A' && value[3] != 'B')) {
			s->card_img_invalid = SANE_TRUE;
		} else {
			SANE_Bool back = value[3] == 'B';
			if (s->card_img_typed && s->backside != back)
				s->card_img_invalid = SANE_TRUE;
			s->card_img_typed = SANE_TRUE;
			s->backside = back;
		}
		return SANE_STATUS_GOOD;
	}

	/* Reject partial numbers, extra fields and a second end, even when
	 * stock epsonds would ignore a short field or parse a numeric prefix. */
	int width = card_number(&value, &len);
	if (!memcmp(token, "pst", 3)) {
		int dummy = card_number(&value, &len);
		int height = card_number(&value, &len);
		if (width < 0 || dummy < 0 || height < 0 || len ||
		    (s->dummy >= 0 && (s->card_pst_width != width ||
		     s->dummy != dummy || s->card_pst_height != height)))
			s->card_img_invalid = SANE_TRUE;
		s->card_pst_width = width;
		s->dummy = dummy;
		s->card_pst_height = height;
		return SANE_STATUS_GOOD;
	}

	int height = card_number(&value, &len);
	if (s->width_temp || width <= 0 || height <= 0 || len)
		s->card_img_invalid = SANE_TRUE;
	s->width_temp = width;
	s->height_temp = height;
	s->eof = SANE_TRUE;
	return SANE_STATUS_EOF;
}
