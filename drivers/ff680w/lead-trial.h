/* SPDX-License-Identifier: GPL-2.0-only
 * Only built into the standalone --lead-trial module. The caller already
 * checked the serial and positions on this still-reserved Wi-Fi connection.
 * Never send arbitrary maintenance data or change a lateral origin. */
static SANE_Bool
trial_connection(const epsonds_scanner *s)
{
	return s && s->hw && s->hw->connection == SANE_EPSONDS_NET &&
		s->hw->sane.model && !strcmp(s->hw->sane.model, "FF-680W") &&
		s->hw->card_serial[0] && !s->locked && !s->scanning && !s->card_mode;
}

/* Inspection ended its maintenance session with FIN. Re-enter control
 * on the very same reservation before the ordinary verified scan. */
SANE_Status
sane_epsonds_trial_control_v1(SANE_Handle handle)
{
	return trial_connection(handle) ? eds_lock(handle) : SANE_STATUS_INVAL;
}

static int
trial_value(const char *field)
{
	/* Decimal replies can switch widths even for the same position. */
	if (!strcmp(field, "d-50") || !strcmp(field, "i-000050"))
		return -50;
	int len = strlen(field);
	int value = card_number(&field, &len);
	return len ? -1 : value;
}

/* Limit this experiment to the observed +/-118 range, starting at zero. */
static SANE_Bool
trial_range(const char *value)
{
	if (!strncmp(value, "RANG", 4))
		value += 4;
	return !strncmp(value, "i-000118", 8) && trial_value(value + 8) == 118;
}

static SANE_Bool
trial_matches(const struct card_positions *current, int front, int back)
{
	return trial_value(current->front) == front && trial_value(current->back) == back &&
		trial_value(current->origin) == 0;
}

/* Each command changes exactly one TOP value. Verify both after every
 * acknowledgement. A lost reply never causes a second write. */
static SANE_Status
trial_set(epsonds_scanner *s, char *command, int front, int back)
{
	struct card_parameters response = {.scanner = s};
	struct card_positions pos = {0};
	SANE_Status status = esci2_cmd(s, "PARAx0000000", 12, command, strlen(command),
		&response, card_parameter_cb);
	if (status != SANE_STATUS_GOOD || !response.accepted)
		return SANE_STATUS_IO_ERROR;
	status = esci2_cmd(s, "RESAx0000000", 12, NULL, 0, &pos, card_position_values_cb);
	return status == SANE_STATUS_GOOD && trial_matches(&pos, front, back)
		? SANE_STATUS_GOOD : SANE_STATUS_IO_ERROR;
}

/* Report the last attempted channel, even if its acknowledgement was lost.
 * The host can then recover an untouched second channel without ever
 * repeating a write. Keep in sync with lead_trial.py. */
enum trial_result { VERIFIED, NO_WRITE, FRONT_UNCONFIRMED, BACK_UNCONFIRMED, NOT_READY };

/* +40 moved the image toward the leading edge. It is now recovery-only.
 * Select the expected code from the journal, never reset the other trial.
 * An interrupted first change can be restored alone. */
SANE_Int
sane_epsonds_trial_move_v2(SANE_Handle handle, SANE_Bool restore, SANE_Int shift)
{
	epsonds_scanner *s = handle;
	struct card_inspection info = {0};
	enum trial_result failed = NO_WRITE;
	if (!trial_connection(s) || (restore != SANE_FALSE && restore != SANE_TRUE) ||
	    (shift != -50 && !(restore && shift == 40)))
		return NO_WRITE;
	/* Test live feeder status before any adjustment. An empty or jammed
	 * feeder after the scan must never prevent restoration. */
	if (!restore) {
		if (eds_lock(s) != SANE_STATUS_GOOD)
			return NO_WRITE;
		SANE_Status ready = esci2_cmd_simple(s, "STATx0000000", card_status_cb);
		if (esci2_fin(s) != SANE_STATUS_GOOD || ready != SANE_STATUS_GOOD)
			return NOT_READY;
	}
	SANE_Status status = eds_control(s, "\x1cZ", 2);
	if (status != SANE_STATUS_GOOD)
		return NO_WRITE;
	s->locked = SANE_TRUE;
	status = card_read_positions(s, &info);
	int front = trial_value(info.current.front), back = trial_value(info.current.back);
	int goal = restore ? 0 : -50;
	if (status == SANE_STATUS_GOOD) {
		if (!trial_range(info.ranges.front) || !trial_range(info.ranges.back) ||
		    trial_value(info.current.origin) != 0 ||
		    (front != 0 && !(restore && front == shift)) ||
		    (back != 0 && !(restore && back == shift)))
			status = SANE_STATUS_INVAL;
	}
	if (status == SANE_STATUS_GOOD && front != goal) {
		failed = FRONT_UNCONFIRMED;
		status = trial_set(s, restore ? "#ADFTOPFi0000000" : "#ADFTOPFi-000050", goal, back);
	}
	if (status == SANE_STATUS_GOOD && back != goal) {
		failed = BACK_UNCONFIRMED;
		status = trial_set(s, restore ? "#ADFTOPBi0000000" : "#ADFTOPBi-000050", goal, goal);
	}
	SANE_Status finish = esci2_fin(s);
	return status == SANE_STATUS_GOOD && finish == SANE_STATUS_GOOD ? VERIFIED : failed;
}
