/* SPDX-License-Identifier: GPL-2.0-only
 * Private FF-680W entry points included after sane_start in epsonds.c.
 * Opening a device already retrieved CAPA. None of these setters does I/O. */
SANE_Int
sane_epsonds_card_flags_v1(SANE_Handle handle)
{
	epsonds_scanner *s = handle;
	if (!s || !s->hw->sane.model || strcmp(s->hw->sane.model, "FF-680W"))
		return -1;
	return s->hw->card_caps & (CARD_OVSN | CARD_OVTN | CARD_PEDT);
}

/* Separate entry points keep older clients and the inspection struct ABI intact. */
SANE_Int
sane_epsonds_card_formats_v1(SANE_Handle handle, SANE_Int limits[2])
{
	const epsonds_scanner *s = handle;
	if (!limits || sane_epsonds_card_flags_v1(handle) < 0)
		return -1;
	limits[0] = s->hw->card_jpeg_min;
	limits[1] = s->hw->card_jpeg_max;
	return s->hw->card_caps & (CARD_JPEG | CARD_RAW | CARD_DFL1 | CARD_DFL2 | CARD_DFL3);
}

SANE_Status
sane_epsonds_card_options_v1(SANE_Handle handle, SANE_Bool detail, SANE_Int detection)
{
	epsonds_scanner *s = handle;
	SANE_Int limits[2];
	SANE_Int caps = sane_epsonds_card_formats_v1(handle, limits);
	if (caps < 0 || !s->card_mode || s->scanning ||
	    (detection && detection != CARD_DFL1 && detection != CARD_DFL2 && detection != CARD_DFL3))
		return SANE_STATUS_INVAL;
	if ((detection && !(caps & detection)) ||
	    !(caps & (s->mode_jpeg ? CARD_JPEG : CARD_RAW)) ||
	    (detail && (!s->mode_jpeg || limits[1] != 100)))
		return SANE_STATUS_UNSUPPORTED;
	s->card_detail = detail;
	s->card_dfd = detection;
	return SANE_STATUS_GOOD;
}

/* Return the available flags even if the requested combination is absent.
 * In that case leave the handle unprepared and refuse the private scan. */
SANE_Int
sane_epsonds_card_prepare_v2(SANE_Handle handle, SANE_Int flags)
{
	epsonds_scanner *s = handle;
	SANE_Int caps = sane_epsonds_card_flags_v1(handle);
	if (caps < 0 || s->scanning || s->card_mode || !s->hw->adf_is_duplex ||
	    strcmp(source_list[s->val[OPT_SOURCE].w], STRING_ADFDUPLEX) != 0 ||
	    s->val[OPT_ADF_CRP].w || s->val[OPT_ADF_SKEW].w ||
	    s->val[OPT_MODE].w != MODE_COLOR || s->val[OPT_DEPTH].w != 8 ||
	    (s->val[OPT_RESOLUTION].w != 300 && s->val[OPT_RESOLUTION].w != 600) ||
	    (flags && flags != CARD_OVSN && flags != CARD_OVTN && flags != (CARD_OVSN | CARD_PEDT)))
		return -1;
	if ((caps & flags) == flags) {
		s->card_mode = SANE_TRUE;
		s->card_flags = flags;
	}
	return caps;
}

/* Arm the pilot before sane_start. No I/O and no change to ordinary calibration. */
SANE_Status
sane_epsonds_card_pilot_v1(SANE_Handle handle)
{
	epsonds_scanner *s = handle;
	if (!s || !s->card_mode || s->scanning || s->card_pilot)
		return SANE_STATUS_INVAL;
	s->card_pilot = SANE_TRUE;
	return SANE_STATUS_GOOD;
}

/* A cached active RESA, never the idle capabilities or the requested flags. */
SANE_Status
sane_epsonds_card_applied_v1(SANE_Handle handle, SANE_Int feed[2])
{
	const epsonds_scanner *s = handle;
	if (!s || !feed || !s->card_mode || s->card_check != 1)
		return SANE_STATUS_INVAL;
	feed[0] = s->card_applied_speed;
	feed[1] = s->card_applied_dfd;
	return SANE_STATUS_GOOD;
}

/* Preserve the original boolean ABI for an existing client. */
SANE_Int
sane_epsonds_card_prepare_v1(SANE_Handle handle, SANE_Bool overscan)
{
	SANE_Int caps = sane_epsonds_card_prepare_v2(handle, overscan ? CARD_OVSN : 0);
	return caps < 0 ? -1 : !!(caps & CARD_OVSN);
}

/* No I/O. Expose the verified ACQ in pixels, or the pre-feed step that
 * failed (-1 PARA, -2 RESA, -3 pilot profile). Zero means no readback. */
SANE_Int
sane_epsonds_card_window_v1(SANE_Handle handle, SANE_Int window[4])
{
	const epsonds_scanner *s = handle;
	if (!s || !s->card_mode || !window)
		return 0;
	if (s->card_check == 1) {
		window[0] = s->left;
		window[1] = s->top;
		window[2] = s->params.pixels_per_line;
		window[3] = s->params.lines;
	}
	return s->card_check;
}

/* Separate per-pass setting. The check itself never calls this function. */
SANE_Status
sane_epsonds_card_speed_v1(SANE_Handle handle, SANE_Int speed)
{
	epsonds_scanner *s = handle;
	if (!s || !s->card_mode || s->scanning)
		return SANE_STATUS_INVAL;
	if ((speed == 1 && (s->hw->card_caps & CARD_FAST)) || (speed == 2 && (s->hw->card_caps & CARD_SLOW))) {
		s->card_speed = speed;
		return SANE_STATUS_GOOD;
	}
	return SANE_STATUS_UNSUPPORTED;
}

/* Return a borrowed, length-checked IMG block. The client copies it before
 * the next call and uses each face's PEN dimensions, without SANE padding. */
struct card_chunk {
	const SANE_Byte *data;
	SANE_Int size, back, jpeg, dummy, width, height;
};

/* v2 requires this IMG's own side for pixels, row metadata and PEN.
 * An empty poll supplies no evidence for the next reply. On ambiguous
 * headers only, return the length-checked payload with back = -1 so a
 * client can retain it separately without assigning it to either page. */
SANE_Status
sane_epsonds_card_read_v2(SANE_Handle handle, struct card_chunk *out)
{
	epsonds_scanner *s = (epsonds_scanner *)handle;
	SANE_Status status;
	if (!s || !out || !s->card_mode || !s->scanning)
		return SANE_STATUS_INVAL;
	*out = (struct card_chunk){0};
	s->card_img_typed = s->card_img_invalid = SANE_FALSE;
	s->dummy = -1;
	s->width_temp = s->height_temp = 0;
	status = esci2_img(s, &out->size);
	if (status != SANE_STATUS_GOOD && status != SANE_STATUS_EOF)
		return status;
	out->data = s->buf;
	if (s->card_img_invalid || (!s->card_img_typed &&
	    (out->size || s->dummy >= 0 || status == SANE_STATUS_EOF))) {
		out->back = -1;
		return SANE_STATUS_IO_ERROR;
	}
	out->back = s->backside;
	out->jpeg = s->mode_jpeg;
	out->dummy = s->dummy;
	out->width = s->width_temp;
	out->height = s->height_temp;
	return status;
}

/* Existing clients get the same checks without a new error payload. */
SANE_Status
sane_epsonds_card_read_v1(SANE_Handle handle, struct card_chunk *out)
{
	SANE_Status status = sane_epsonds_card_read_v2(handle, out);
	if (out && status != SANE_STATUS_GOOD && status != SANE_STATUS_EOF)
		*out = (struct card_chunk){0};
	return status;
}
