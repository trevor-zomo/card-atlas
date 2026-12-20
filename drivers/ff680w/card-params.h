/* SPDX-License-Identifier: GPL-2.0-only
 * Included before capa_cb in epsonds-cmd.c. CAPA advertises options. Only
 * a control-mode RESA after PARA can confirm the settings for this pass. */
static SANE_Int
card_adf_flags(const char *value, int len)
{
	static const struct { char code[4]; SANE_Int flag; } codes[] = {
		{"DPLX", CARD_DPLX}, {"OVSN", CARD_OVSN}, {"OVTN", CARD_OVTN},
		{"PEDT", CARD_PEDT}, {"FAST", CARD_FAST}, {"SLOW", CARD_SLOW},
		{"SKEW", CARD_EDIT}, {"CRP ", CARD_EDIT}, {"CRPI", CARD_EDIT}
	};
	SANE_Int flags = 0;
	if (len % 4)
		return 0;
	for (int i = 0; i < len; i += 4)
		for (size_t j = 0; j < sizeof(codes) / sizeof(codes[0]); ++j)
			if (!memcmp(value + i, codes[j].code, 4))
				flags |= codes[j].flag;
	return flags;
}

/* ACQ is left, top, width and height in pixels. Compare all four fields,
 * accepting decimal widths used by the scanner, never partial integers. */
static SANE_Bool
card_same_area(const epsonds_scanner *s, const char *value, int len)
{
	const SANE_Int expected[] = {s->left, s->top, s->params.pixels_per_line, s->params.lines};
	for (int i = 0; i < 4; ++i) {
		if (len < 4 || (*value != 'd' && *value != 'i'))
			return SANE_FALSE;
		int size = *value == 'd' ? 4 : 8;
		if (len < size)
			return SANE_FALSE;
		int n = 0;
		for (int j = 1; j < size; ++j) {
			if (value[j] < '0' || value[j] > '9')
				return SANE_FALSE;
			n = n * 10 + (value[j] - '0');
		}
		if (n != expected[i])
			return SANE_FALSE;
		len -= size;
		value += size;
	}
	return len == 0;
}

struct card_parameters {
	const epsonds_scanner *scanner;
	SANE_Bool accepted, adf, area;
};

static SANE_Status
card_parameter_cb(void *opaque, char *token, int len)
{
	struct card_parameters *p = opaque;
	const epsonds_scanner *s = p->scanner;
	const char *value = token + 3;
	if (!memcmp(token, "err", 3) || !memcmp(token, "nrd", 3))
		return SANE_STATUS_IO_ERROR;
	if (!memcmp(token, "par", 3)) {
		/* A lost or missing parameter block must never trigger TRDT. */
		if (p->accepted || len != 4 || memcmp(value, "OK  ", 4))
			return SANE_STATUS_INVAL;
		p->accepted = SANE_TRUE;
	} else if (!memcmp(token, "ADF", 3)) {
		SANE_Int actual = card_adf_flags(value, len);
		SANE_Int expected = CARD_DPLX | s->card_flags;
		if (s->card_speed == 1)
			expected |= CARD_FAST;
		else if (s->card_speed == 2)
			expected |= CARD_SLOW;
		else
			actual &= ~(CARD_FAST | CARD_SLOW);
		if (!p->accepted || p->adf || actual != expected)
			return SANE_STATUS_INVAL;
		p->adf = SANE_TRUE;
	} else if (!memcmp(token, "ACQ", 3)) {
		if (!p->accepted || p->area || !card_same_area(s, value, len))
			return SANE_STATUS_INVAL;
		p->area = SANE_TRUE;
	}
	return SANE_STATUS_GOOD;
}

static SANE_Status
card_set_parameters(epsonds_scanner *s, char *parameters, int len)
{
	struct card_parameters p = {.scanner = s};
	s->card_check = -1;
	SANE_Status status = esci2_cmd(s, "PARAx0000000", 12, parameters, len, &p, card_parameter_cb);
	if (status != SANE_STATUS_GOOD)
		return status;
	if (!p.accepted)
		return SANE_STATUS_INVAL;
	s->card_check = 0;
	if (!s->card_flags)
		return SANE_STATUS_GOOD;

	/* Ask only for the active feeder flags and window, never maintenance
	 * data. Require both in this response, independent of device discovery. */
	p.adf = p.area = SANE_FALSE;
	s->card_check = -2;
	status = esci2_cmd(s, "RESAx0000000", 12, "#ADF#ACQ", 8, &p, card_parameter_cb);
	if (status != SANE_STATUS_GOOD)
		return status;
	if (!p.adf || !p.area)
		return SANE_STATUS_INVAL;
	s->card_check = 1;
	return SANE_STATUS_GOOD;
}
