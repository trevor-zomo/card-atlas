/* SPDX-License-Identifier: GPL-2.0-only
 * Included before capa_cb in epsonds-cmd.c. CAPA advertises options. Only
 * a control-mode RESA after PARA can confirm the settings for this pass. */
static SANE_Int
card_adf_flag(const char *value)
{
	static const struct { char code[4]; SANE_Int flag; } codes[] = {
		{"DPLX", CARD_DPLX}, {"OVSN", CARD_OVSN}, {"OVTN", CARD_OVTN},
		{"PEDT", CARD_PEDT}, {"FAST", CARD_FAST}, {"SLOW", CARD_SLOW},
		{"DFL1", CARD_DFL1}, {"DFL2", CARD_DFL2}, {"DFL3", CARD_DFL3},
		{"SKEW", CARD_EDIT}, {"CRP ", CARD_EDIT}, {"CRPI", CARD_EDIT}
	};
	for (size_t j = 0; j < sizeof(codes) / sizeof(codes[0]); ++j)
		if (!memcmp(value, codes[j].code, 4))
			return codes[j].flag;
	return 0;
}

/* Nonnegative ESC/I-2 decimals only. A truncated field is never zero. */
static int
card_number(const char **cursor, int *remaining)
{
	const char *value = *cursor;
	if (*remaining < 4 || (*value != 'd' && *value != 'i'))
		return -1;
	int size = *value == 'd' ? 4 : 8;
	if (*remaining < size)
		return -1;
	int n = 0;
	for (int j = 1; j < size; ++j) {
		if (value[j] < '0' || value[j] > '9')
			return -1;
		n = n * 10 + (value[j] - '0');
	}
	*remaining -= size;
	*cursor += size;
	return n;
}

/* Only CAPA describes usable formats. In particular a JPEG-only FF-680W
 * can report RAW in its idle (monochrome, 50 dpi) RESA response. */
static void
card_capability(epsonds_scanner *s, const char *token, int len)
{
	const char *value = token + 3;
	if (!memcmp(token, "ADF", 3) && !(len % 4)) {
		for (int i = 0; i < len; i += 4)
			s->hw->card_caps |= card_adf_flag(value + i);
		if (s->hw->card_caps & CARD_DPLX)
			s->hw->adf_is_duplex = SANE_TRUE;
	} else if (len >= 8 && !(len % 4) && !memcmp(token, "FMTLIST", 7)) {
		for (int i = 4; i < len; i += 4) {
			if (!memcmp(value + i, "JPG ", 4))
				s->hw->card_caps |= CARD_JPEG;
			if (!memcmp(value + i, "RAW ", 4))
				s->hw->card_caps |= CARD_RAW;
		}
	} else if (!memcmp(token, "JPG", 3)) {
		/* Duplicated or malformed limits cannot authorize a quality change. */
		int previous = s->hw->card_jpeg_max;
		s->hw->card_jpeg_max = -1;
		if (previous || len < 12 || memcmp(value, "RANG", 4))
			return;
		value += 4;
		len -= 4;
		int low = card_number(&value, &len);
		int high = card_number(&value, &len);
		if (!len && low >= 1 && low <= high && high <= 100) {
			s->hw->card_jpeg_min = low;
			s->hw->card_jpeg_max = high;
		}
	}
}

/* ACQ is left, top, width and height in pixels. */
static SANE_Bool
card_same_area(const epsonds_scanner *s, const char *value, int len)
{
	const SANE_Int expected[] = {s->left, s->top, s->params.pixels_per_line, s->params.lines};
	for (int i = 0; i < 4; ++i)
		if (card_number(&value, &len) != expected[i])
			return SANE_FALSE;
	return len == 0;
}

enum {
	CHECK_ADF = 1, CHECK_ACQ = 2, CHECK_COL = 4, CHECK_RSM = 8,
	CHECK_RSS = 16, CHECK_FMT = 32, CHECK_JPG = 64
};

struct card_parameters {
	const epsonds_scanner *scanner;
	SANE_Bool accepted, detection;
	SANE_Int adf, tone;
	int required, seen;
};

/* A full FF-680W result starts with a bare #ADF source selector.
 * #ADFDPLX and the other flags can follow as separate records. Require
 * explicit duplex, and reject repeats/conflicts even across records. */
static SANE_Status
card_applied_adf(struct card_parameters *p, const char *value, int len)
{
	if (!p->required || len % 4 || (!len && (p->seen & CHECK_ADF)))
		return SANE_STATUS_INVAL;
	p->seen |= CHECK_ADF;
	for (int i = 0; i < len; i += 4) {
		const char *code = value + i;
		if (!memcmp(code, "DFL", 3)) {
			if (p->detection)
				return SANE_STATUS_INVAL;
			p->detection = SANE_TRUE;
			if (code[3] == '0')
				continue;
		}
		SANE_Int flag = card_adf_flag(code);
		if (!flag || (p->adf & flag))
			return SANE_STATUS_INVAL;
		p->adf |= flag;
	}
	return SANE_STATUS_GOOD;
}

static SANE_Bool
card_matching_adf(const struct card_parameters *p)
{
	const epsonds_scanner *s = p->scanner;
	SANE_Int expected = CARD_DPLX | s->card_flags | s->card_dfd;
	if (s->card_speed == 1)
		expected |= CARD_FAST;
	else if (s->card_speed == 2)
		expected |= CARD_SLOW;
	else if ((p->adf & (CARD_FAST | CARD_SLOW)) != (CARD_FAST | CARD_SLOW))
		expected |= p->adf & (CARD_FAST | CARD_SLOW);
	return p->adf == expected;
}

/* A linear pass must never feed with a curve still active. The scanner echoes
 * its tables and matrix in the full result. Refuse any that differ or repeat.
 * Ignore a table that a color scan does not use. */
static SANE_Status
card_applied_tone(struct card_parameters *p, const char *token, int len)
{
	static const char colors[][4] = {"RED ", "GRN ", "BLU "};
	const unsigned char *value = (const unsigned char *)token + 3;
	int part = 0;
	if (!memcmp(token, "CMX", 3)) {
		part = 8;
		if (len == 8 + 9 && !memcmp(value, "UM08h009", 8)) {
			for (int i = 0; i < 9; ++i)
				if (value[8 + i] != (i % 4 ? 0 : 32))
					return SANE_STATUS_INVAL;
		} else if (len != 4 || memcmp(value, "UNIT", 4)) {
			return SANE_STATUS_INVAL;
		}
	} else {
		for (int i = 0; i < 3; ++i)
			if (len >= 4 && !memcmp(value, colors[i], 4))
				part = 1 << i;
		if (!part)
			return SANE_STATUS_GOOD;
		if (len != 8 + 256)
			return SANE_STATUS_INVAL;
		for (int i = 0; i < 256; ++i)
			if (value[8 + i] != i)
				return SANE_STATUS_INVAL;
	}
	if (!p->required || (p->tone & part))
		return SANE_STATUS_INVAL;
	p->tone |= part;
	return SANE_STATUS_GOOD;
}

/* STAT uses upper-case ERR. Other command headers use lower-case err.
 * A non-stop double-feed notification can accompany the last pixels. */
static SANE_Status
card_status_cb(void *opaque, char *token, int len)
{
	(void) opaque;
	if (len == 4 && !memcmp(token, "dfiDFED", 7))
		return SANE_STATUS_JAMMED;
	if (len == 4 && !memcmp(token, "atnCAN ", 7))
		return SANE_STATUS_CANCELLED;
	if (!memcmp(token, "nrd", 3))
		return SANE_STATUS_DEVICE_BUSY;
	if (memcmp(token, "ERR", 3) && memcmp(token, "err", 3))
		return SANE_STATUS_GOOD;
	if (len == 8 && !memcmp(token + 3, "ADF ", 4)) {
		const char *cause = token + 7;
		if (!memcmp(cause, "PE  ", 4))
			return SANE_STATUS_NO_DOCS;
		if (!memcmp(cause, "OPN ", 4))
			return SANE_STATUS_COVER_OPEN;
		if (!memcmp(cause, "DFED", 4) || !memcmp(cause, "PJ  ", 4))
			return SANE_STATUS_JAMMED;
	}
	return SANE_STATUS_IO_ERROR;
}

static SANE_Status
card_parameter_cb(void *opaque, char *token, int len)
{
	struct card_parameters *p = opaque;
	const epsonds_scanner *s = p->scanner;
	const char *value = token + 3;
	int field = 0;
	SANE_Status status = card_status_cb(opaque, token, len);
	if (status != SANE_STATUS_GOOD)
		return status;
	if (!memcmp(token, "par", 3)) {
		/* A lost or missing parameter block must never trigger TRDT. */
		if (p->accepted || p->required || len != 4 || memcmp(value, "OK  ", 4))
			return SANE_STATUS_INVAL;
		p->accepted = SANE_TRUE;
	} else if (!memcmp(token, "ADF", 3)) {
		return card_applied_adf(p, value, len);
	} else if (s->card_linear && (!memcmp(token, "GMT", 3) || !memcmp(token, "CMX", 3))) {
		return card_applied_tone(p, token, len);
	} else if (!memcmp(token, "ACQ", 3)) {
		if (!card_same_area(s, value, len))
			return SANE_STATUS_INVAL;
		field = CHECK_ACQ;
	} else if (!memcmp(token, "COL", 3)) {
		if (len != 4 || memcmp(value, "C024", 4))
			return SANE_STATUS_INVAL;
		field = CHECK_COL;
	} else if (!memcmp(token, "FMT", 3)) {
		if (len != 4 || memcmp(value, s->mode_jpeg ? "JPG " : "RAW ", 4))
			return SANE_STATUS_INVAL;
		field = CHECK_FMT;
	} else if (!memcmp(token, "RSM", 3) || !memcmp(token, "RSS", 3)) {
		if (card_number(&value, &len) != s->val[OPT_RESOLUTION].w || len)
			return SANE_STATUS_INVAL;
		field = token[2] == 'M' ? CHECK_RSM : CHECK_RSS;
	} else if (s->mode_jpeg && !memcmp(token, "JPG", 3)) {
		if (card_number(&value, &len) != (s->card_detail ? 100 : 90) || len)
			return SANE_STATUS_INVAL;
		field = CHECK_JPG;
	}
	if (field) {
		if (!(p->required & field) || (p->seen & field))
			return SANE_STATUS_INVAL;
		p->seen |= field;
	}
	return SANE_STATUS_GOOD;
}

static SANE_Status
card_set_parameters(epsonds_scanner *s, char *parameters, int len)
{
	struct card_parameters p = {.scanner = s};
	s->card_check = -1;
	/* A matching readback of a miscentered request is still the wrong
	 * pilot window. Check the calculated ACQ before PARA, then compare
	 * every coordinate again in the active RESA before TRDT. */
	if (s->card_pilot &&
	    (s->left != 1251 || s->top != 0 || s->params.pixels_per_line != 2592 ||
	     s->params.lines != 2362 || s->val[OPT_RESOLUTION].w != 600 ||
	     s->card_flags != (CARD_OVSN | CARD_PEDT) || !s->mode_jpeg ||
	     !s->card_detail || s->card_linear || s->card_speed || s->card_dfd)) {
		s->card_check = -3;
		return SANE_STATUS_INVAL;
	}
	SANE_Status status = esci2_cmd(s, "PARAx0000000", 12, parameters, len, &p, card_parameter_cb);
	if (status != SANE_STATUS_GOOD)
		return status;
	if (!p.accepted)
		return SANE_STATUS_INVAL;
	s->card_check = 0;
	if (!s->card_flags && !s->card_detail && !s->card_dfd && !s->card_speed && !s->card_linear)
		return SANE_STATUS_GOOD;

	/* The unit answers a filtered request with just #ADF and #ACQ.
	 * Read the full active settings once, after PARA and before TRDT. */
	p.required = CHECK_ADF | CHECK_ACQ | CHECK_COL | CHECK_RSM | CHECK_RSS | CHECK_FMT;
	if (s->mode_jpeg)
		p.required |= CHECK_JPG;
	s->card_check = -2;
	status = esci2_cmd(s, "RESAx0000000", 12, NULL, 0, &p, card_parameter_cb);
	if (status != SANE_STATUS_GOOD)
		return status;
	if (p.seen != p.required || !card_matching_adf(&p))
		return SANE_STATUS_INVAL;
	/* No DFL field and an explicit DFL0 carry different evidence. An
	 * omitted speed flag says nothing about the physical Slow Mode lamp. */
	s->card_applied_dfd = p.detection ? p.adf & (CARD_DFL1 | CARD_DFL2 | CARD_DFL3) : -1;
	s->card_applied_speed = (p.adf & CARD_FAST) ? 1 : (p.adf & CARD_SLOW) ? 2 : 0;
	s->card_applied_tone = p.tone;
	s->card_check = 1;
	return SANE_STATUS_GOOD;
}
