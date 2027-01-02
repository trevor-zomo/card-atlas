/* SPDX-License-Identifier: GPL-2.0-only
 * Included at the end of epsonds-cmd.c. Only the fields defined here cross
 * the private ABI. Keep in sync with card_driver._Inspection. */
struct card_positions {
	char front[32], back[32], origin[32];
};

struct card_inspection {
	SANE_Int duplex, overscan, fast, slow, prefeed, size_x, size_y, stage;
	char serial[64];
	struct card_positions ranges, current;
};

/* Keep the numeric fields encoded until the client has checked their full
 * widths and signs. Discard unrelated maintenance data, including counters. */
static SANE_Status
card_position_cb(void *opaque, char *token, int len)
{
	struct card_positions *p = opaque;
	char *field;
	SANE_Status status = card_status_cb(NULL, token, len);
	if (status != SANE_STATUS_GOOD)
		return status;
	if (!p || len < 4 || memcmp(token, "ADF", 3))
		return SANE_STATUS_GOOD;
	if (!memcmp(token + 3, "TOPF", 4))
		field = p->front;
	else if (!memcmp(token + 3, "TOPB", 4))
		field = p->back;
	else if (!memcmp(token + 3, "ORGM", 4))
		field = p->origin;
	else
		return SANE_STATUS_GOOD;
	len -= 4;
	if (*field || len < 1 || (size_t)len >= sizeof(p->front))
		return SANE_STATUS_IO_ERROR;
	memcpy(field, token + 7, len);
	field[len] = '\0';
	return SANE_STATUS_GOOD;
}

static SANE_Status
card_position_limits_cb(void *opaque, char *token, int len)
{
	/* The FF-680W advertises ERR choices in maintenance CAPA. This
	 * declaration is data, distinct from ERR + part + cause in STAT. */
	if (len >= 8 && !(len % 4) && !memcmp(token, "ERRLIST", 7))
		return SANE_STATUS_GOOD;
	return card_position_cb(opaque, token, len);
}

static SANE_Status
card_position_values_cb(void *opaque, char *token, int len)
{
	/* Maintenance RESA includes a five-entry ERR record. Accept only the
	 * observed four-byte choices, never an ADF error or a command failure.
	 * Keep this interpretation out of STAT, PARA and image transfers. */
	if (len == 20 && !memcmp(token, "ERR", 3)) {
		static const char codes[][4] = {"NONE", "DCM ", "ERR ", "PJ  ", "OPN ", "PE  ", "CLR "};
		for (int i = 0; i < len; i += 4) {
			size_t j = 0;
			while (j < sizeof(codes) / sizeof(codes[0]) && memcmp(token + 3 + i, codes[j], 4))
				++j;
			if (j == sizeof(codes) / sizeof(codes[0]))
				return SANE_STATUS_IO_ERROR;
		}
		return SANE_STATUS_GOOD;
	}
	return card_position_cb(opaque, token, len);
}

static SANE_Status
card_read_positions(epsonds_scanner *s, struct card_inspection *out)
{
	out->stage = 2;
	SANE_Status status = esci2_cmd(s, "INFOx0000000", 12, NULL, 0, NULL, card_position_cb);
	if (status == SANE_STATUS_GOOD) {
		out->stage = 3;
		status = esci2_cmd(s, "CAPAx0000000", 12, NULL, 0, &out->ranges, card_position_limits_cb);
	}
	if (status == SANE_STATUS_GOOD) {
		out->stage = 4;
		status = esci2_cmd(s, "RESAx0000000", 12, NULL, 0, &out->current, card_position_values_cb);
	}
	return status;
}

/* One-shot query on a freshly opened handle. No paper motion, parameter
 * writes, or generic command interface. A denied maintenance session does
 * not invalidate the capability flags obtained by sane_open. */
SANE_Status
sane_epsonds_card_inspect_v1(SANE_Handle handle, struct card_inspection *out)
{
	epsonds_scanner *s = handle;
	SANE_Status status, finish;
	if (!s || !out || !s->locked || s->scanning || s->card_mode ||
	    !s->hw->sane.model || strcmp(s->hw->sane.model, "FF-680W"))
		return SANE_STATUS_INVAL;
	memset(out, 0, sizeof(*out));
	out->duplex = s->hw->adf_is_duplex;
	out->overscan = !!(s->hw->card_caps & CARD_OVSN);
	out->fast = !!(s->hw->card_caps & CARD_FAST);
	out->slow = !!(s->hw->card_caps & CARD_SLOW);
	out->prefeed = s->hw->adf_prefeed;
	out->size_x = s->hw->adf_has_overscan_size ? s->hw->adf_overscan_x : -1;
	out->size_y = s->hw->adf_has_overscan_size ? s->hw->adf_overscan_y : -1;
	memcpy(out->serial, s->hw->card_serial, sizeof(out->serial));

	/* A full check also asks for the live status, as Epson's own software does
	 * after it connects. The reply can report dirty glass and is only logged. */
	if (card_replies.listen)
		esci2_cmd(s, "STATx0000000", 12, NULL, 0, NULL, NULL);
	status = esci2_fin(s);
	if (status != SANE_STATUS_GOOD)
		return status;
	out->stage = 1;
	status = eds_control(s, "\x1cZ", 2);
	if (status != SANE_STATUS_GOOD)
		return status;
	s->locked = SANE_TRUE;
	status = card_read_positions(s, out);
	finish = esci2_fin(s);
	if (finish != SANE_STATUS_GOOD) {
		out->stage = 0;
		return finish;
	}
	if (status == SANE_STATUS_GOOD)
		out->stage = 5;
	return status;
}
