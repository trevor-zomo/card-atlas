/* SPDX-License-Identifier: GPL-2.0-only
 * Included after card-scan.h in epsonds.c. The stock request loads a document
 * curve into the scanner that turns the darkest 38 levels black and the
 * brightest 46 white before the JPEG is made. A linear pass loads straight
 * tables and a neutral matrix instead, in the same fields. Everything else in
 * the request stays. Epson's own driver also asks for straight tables and
 * curves the image later. */
SANE_Status
sane_epsonds_card_tone_v1(SANE_Handle handle, SANE_Bool linear)
{
	epsonds_scanner *s = handle;
	if (!s || !s->card_mode || s->scanning || (linear != SANE_FALSE && linear != SANE_TRUE))
		return SANE_STATUS_INVAL;
	/* Profile 0 has no curve, so there is no usual look to restore. */
	if (linear && !s->hw->lut_id)
		return SANE_STATUS_UNSUPPORTED;
	s->card_linear = linear;
	return SANE_STATUS_GOOD;
}

/* The tables and matrix that the stock request uses for this model, so a
 * client can give a linear image its usual look. Matrix rows are R, G and B
 * in 1/32. No I/O. Returns the parts the scanner reported back as straight,
 * 1 red, 2 green, 4 blue and 8 matrix, or -1 without a verified linear pass. */
SANE_Int
sane_epsonds_card_look_v1(SANE_Handle handle, unsigned char tables[3][256], SANE_Int matrix[9])
{
	const epsonds_scanner *s = handle;
	if (!s || !tables || !matrix || !s->card_linear || s->card_check != 1)
		return -1;
	memcpy(tables[0], LUT_R[s->hw->lut_id], 256);
	memcpy(tables[1], LUT_G[s->hw->lut_id], 256);
	memcpy(tables[2], LUT_B[s->hw->lut_id], 256);
	memcpy(matrix, s->card_matrix, sizeof(s->card_matrix));
	return s->card_applied_tone;
}
