/* WCN3990 H4 vendor events and the initial WLFW service exchange.
 * Wire layouts from Linux btqca.h and ath10k/qmi_wlfw_v01.c. */
#include "transport.h"

static uint16_t
get16(const uint8_t *p)
{
	return (uint16_t)(p[0] | p[1] << 8);
}

static uint32_t
get32(const uint8_t *p)
{
	return get16(p) | (uint32_t)get16(p + 2) << 16;
}

static uint64_t
get64(const uint8_t *p)
{
	return get32(p) | (uint64_t)get32(p + 4) << 32;
}

static void
put16(uint8_t *p, uint16_t v)
{
	p[0] = (uint8_t)v;
	p[1] = (uint8_t)(v >> 8);
}

static int
supported(const struct sr_hci_version *v)
{
	return v->product == 10 && v->rom == 0x0201 && v->soc == 0x40010214;
}

size_t
sr_hci_query(uint8_t *out, size_t capacity)
{
	if (capacity < 5) return 0;
	out[0] = 1;
	put16(out + 1, 0xfc00);
	out[3] = 1;
	out[4] = 0x19;
	return 5;
}

int
sr_hci_receive(struct sr_hci_reader *r, const uint8_t *data, size_t count,
    size_t *consumed, struct sr_hci_version *out)
{
	static const uint8_t prefix[] = {4, 0xff, 14, 0, 2};
	*consumed = 0;
	if (r->used >= sizeof(r->vendor)) return -1;
	while (*consumed < count && r->used < sizeof(r->vendor)) {
		uint8_t b = data[(*consumed)++];
		if (r->used < sizeof(prefix) && b != prefix[r->used]) {
			r->used = 0;
			return -1;
		}
		r->vendor[r->used++] = b;
	}
	if (r->used < sizeof(r->vendor)) return 0;
	r->used = 0;
	struct sr_hci_version v = {
		.product = get32(r->vendor + 5), .patch = get16(r->vendor + 9),
		.rom = get16(r->vendor + 11), .soc = get32(r->vendor + 13)
	};
	if (!supported(&v)) return -1;
	*out = v;
	return 1;
}

static int
valid_tlv(const struct sr_hci_version *chip, const uint8_t *file, size_t size)
{
	if (!file || !supported(chip) || size < 28 ||
	    size - 4 != (get32(file) >> 8)) return 0;
	if (file[0] == 1) {
		if (size != 230260 || get16(file + 16) != chip->product ||
		    get16(file + 18) != chip->rom || get16(file + 20) != 2 ||
		    chip->patch >= 2) return 0;
	} else if (file[0] != 4 || size != 4710) {
		return 0;
	}
	return 1;
}

/* Qualcomm crnv21 contains a type-4 wrapper, BT tags (2) and a second
 * section (3). Only tag 2 of the BT section is the firmware default. */
static const uint8_t *
default_address(const uint8_t *nvm, size_t size)
{
	if (size < 12 || nvm[0] != 4 || nvm[4] != 2) return NULL;
	size_t end = 8 + (get32(nvm + 4) >> 8);
	if (end > size - 4 || nvm[end] != 3 ||
	    (get32(nvm + end) >> 8) != size - end - 4) return NULL;
	const uint8_t *addr = NULL;
	for (size_t pos = 8; pos < end;) {
		if (end - pos < 12) return NULL;
		unsigned id = get16(nvm + pos), len = get16(nvm + pos + 2);
		pos += 12;
		if (len > end - pos) return NULL;
		if (id == 2) {
			if (len != 6 || addr) return NULL;
			addr = nvm + pos;
		}
		pos += len;
	}
	return addr;
}

size_t
sr_hci_read_addr(struct sr_addr_check *c, const struct sr_hci_version *chip,
    const uint8_t *nvm, size_t size, uint8_t *out, size_t capacity)
{
	if (!c || c->reference || !chip || !out || capacity < 4 ||
	    !valid_tlv(chip, nvm, size)) return 0;
	const uint8_t *addr = default_address(nvm, size);
	if (!addr) return 0;
	*c = (struct sr_addr_check){.reference = addr};
	out[0] = 1;
	put16(out + 1, 0x1009);
	out[3] = 0;
	return 4;
}

enum sr_addr_result
sr_hci_addr_event(struct sr_addr_check *c, const uint8_t *data, size_t count,
    size_t *consumed)
{
	/* H4 event, Command Complete, length, command credits, opcode, status.
	 * Command credits are transport state and can vary independently. */
	static const uint8_t prefix[] = {4, 0x0e, 10, 0, 9, 0x10, 0};
	*consumed = 0;
	if (!c || !c->reference || c->used >= 13) return SR_ADDR_ERROR;
	while (*consumed < count) {
		uint8_t b = data[(*consumed)++];
		unsigned i = c->used++;
		if (i < sizeof(prefix)) {
			if (i != 3 && b != prefix[i]) {
				*c = (struct sr_addr_check){0};
				return SR_ADDR_ERROR;
			}
			continue;
		}
		c->nonzero |= b != 0;
		c->not_ff |= b != 0xff;
		c->differs |= b != c->reference[i - sizeof(prefix)];
		if (c->used == 13) {
			enum sr_addr_result result = !c->nonzero ? SR_ADDR_ZERO :
			    !c->not_ff ? SR_ADDR_ERASED : !c->differs ?
			    SR_ADDR_NVM_DEFAULT : SR_ADDR_DISTINCT;
			*c = (struct sr_addr_check){0};
			return result;
		}
	}
	return SR_ADDR_PENDING;
}

size_t
sr_hci_fragment(const struct sr_hci_version *chip, const uint8_t *file,
    size_t size, size_t offset, uint8_t *out, size_t capacity)
{
	if (offset >= size || offset % 243 || !valid_tlv(chip, file, size)) return 0;
	size_t n = size - offset > 243 ? 243 : size - offset;
	if (capacity < 6 + n) return 0;
	out[0] = 1;
	put16(out + 1, 0xfc00);
	out[3] = (uint8_t)(n + 2);
	out[4] = 0x1e;
	out[5] = (uint8_t)n;
	for (size_t i = 0; i < n; ++i) out[6 + i] = file[offset + i];
	return 6 + n;
}

int
sr_hci_start(struct sr_hci_transfer *x, const struct sr_hci_version *chip,
    const uint8_t *file, size_t size)
{
	if ((x->stage != SR_HCI_IDLE && x->stage != SR_HCI_DONE) ||
	    !valid_tlv(chip, file, size)) return -1;
	uint8_t mode = file[0] == 1 ? file[14] : 0;
	if (mode != 0 && mode != 3) return -1;
	*x = (struct sr_hci_transfer){
		.stage = SR_HCI_READY, .chip = *chip, .file = file, .size = size, .mode = mode
	};
	return 0;
}

size_t
sr_hci_next(struct sr_hci_transfer *x, uint8_t *out, size_t capacity)
{
	if (x->stage != SR_HCI_READY) return 0;
	size_t n = sr_hci_fragment(&x->chip, x->file, x->size, x->offset, out, capacity);
	if (n) {
		x->queued = n;
		x->stage = SR_HCI_WRITING;
	}
	return n;
}

void
sr_hci_abort(struct sr_hci_transfer *x)
{
	*x = (struct sr_hci_transfer){.stage = SR_HCI_FAILED};
}

static void
advance_fragment(struct sr_hci_transfer *x)
{
	x->offset += x->queued - 6;
	x->queued = 0;
	if (x->offset == x->size) {
		x->file = NULL;
		x->stage = SR_HCI_DONE;
	} else {
		x->stage = SR_HCI_READY;
	}
}

int
sr_hci_sent(struct sr_hci_transfer *x, size_t bytes)
{
	if (x->stage != SR_HCI_WRITING) return -1;
	if (bytes != x->queued) {
		sr_hci_abort(x);
		return -1;
	}
	/* Mode 3 suppresses intermediate events. The final fragment still
	 * needs the vendor result. Do not invent a command completion. */
	if (x->mode == 3 && x->offset + bytes - 6 < x->size) advance_fragment(x);
	else x->stage = SR_HCI_VENDOR;
	return 0;
}

int
sr_hci_ack(struct sr_hci_transfer *x, const uint8_t *data, size_t size, size_t *used)
{
	const uint8_t vendor[] = {4, 0xff, 3, 0, 4, 0};
	const uint8_t complete[] = {4, 0x0e, 4, 1, 0, 0xfc, 0};
	*used = 0;
	if (x->stage != SR_HCI_VENDOR && x->stage != SR_HCI_COMPLETE) return -1;
	while (*used < size) {
		int vse = x->stage == SR_HCI_VENDOR;
		const uint8_t *expected = vse ? vendor : complete;
		uint8_t byte = data[(*used)++];
		/* The unpatched ROM also emits opcode 0x0000 after an EDL
		 * command. Accept that measured form only in the completion. */
		if (byte != expected[x->used] && !(!vse && x->used == 5 && byte == 0)) {
			sr_hci_abort(x);
			return -1;
		}
		if (++x->used < (vse ? sizeof(vendor) : sizeof(complete))) continue;
		x->used = 0;
		if (vse && x->mode == 0) {
			x->stage = SR_HCI_COMPLETE;
		} else {
			advance_fragment(x);
			return 1;
		}
	}
	return 0;
}

#define SR_MSA_BASE 0x97500000ull
#define SR_MSA_SIZE 0x00100000u

static uint16_t
message(enum sr_wifi_step step)
{
	switch (step) {
	case SR_REGISTER: return 0x20;
	case SR_HOST_CAP: return 0x34;
	case SR_MSA_INFO: return 0x2d;
	case SR_MSA_READY: return 0x2e;
	case SR_CAPABILITIES: return 0x24;
	case SR_SEND_BDF: return 0x25;
	case SR_CAL_REPORT: return 0x26;
	case SR_WLAN_CONFIG: return 0x23;
	case SR_WLAN_MODE: return 0x22;
	default: return 0;
	}
}

static size_t
field(uint8_t *p, uint8_t type, uint64_t value, unsigned width)
{
	p[0] = type;
	put16(p + 1, (uint16_t)width);
	for (unsigned i = 0; i < width; ++i) p[3 + i] = (uint8_t)(value >> (8 * i));
	return 3 + width;
}

void
sr_wifi_reset(struct sr_wifi *s)
{
	*s = (struct sr_wifi){0};
}

const char *
sr_wifi_board_name(const struct sr_wifi *s)
{
	/* SM7150 ath10k board-2.json, bus=snoc, variant=xiaomi_surya.
	 * ff may be explicit or the Linux default for absent board_info. */
	if (s->step != SR_HAVE_BOARD || s->pending || !s->msa_indication ||
	    !s->chip_present || s->chip != 0x30214 || s->family != 0x4001 ||
	    s->board != 0xff) return NULL;
	return "bdf_j20g.bin";
}

int
sr_wifi_board(struct sr_wifi *s, const uint8_t *bdf, size_t size, const uint8_t digest[32])
{
	static const uint8_t j20g[32] = {
		0x69,0x27,0xdf,0x83,0x5c,0x8b,0xe6,0x70,0x12,0xd3,0xf2,0xc1,0x90,0xeb,0x79,0xc6,
		0x2b,0xb6,0x33,0x6d,0x10,0x45,0x4f,0xe6,0x45,0xae,0x7f,0xd0,0x90,0x34,0x58,0x6d
	};
	if (!sr_wifi_board_name(s) || !bdf || size != SR_BDF_SIZE || !digest) return -1;
	for (unsigned i = 0; i < sizeof(j20g); ++i) if (digest[i] != j20g[i]) return -1;
	s->bdf = bdf;
	s->bdf_sent = 0;
	s->step = SR_SEND_BDF;
	return 0;
}

static size_t
bdf_length(const struct sr_wifi *s)
{
	if (!s->bdf || s->bdf_sent >= SR_BDF_SIZE || s->bdf_sent % SR_BDF_CHUNK) return 0;
	uint32_t left = SR_BDF_SIZE - s->bdf_sent;
	return left < SR_BDF_CHUNK ? left : SR_BDF_CHUNK;
}

/* Encode straight into the caller's buffer. Avoid a 6 KiB stack allocation.
 * The offset changes only when the matching response has succeeded. */
static size_t
bdf_request(struct sr_wifi *s, uint16_t txn, uint8_t *out, size_t capacity)
{
	size_t bytes = bdf_length(s);
	if (!bytes || capacity < 41 + bytes) return 0;
	out[0] = 0;
	put16(out + 1, txn);
	put16(out + 3, 0x25);
	size_t n = 7;
	n += field(out + n, 1, 1, 1);
	n += field(out + n, 0x10, 0, 4);
	n += field(out + n, 0x11, SR_BDF_SIZE, 4);
	n += field(out + n, 0x12, s->bdf_sent / SR_BDF_CHUNK, 4);
	out[n++] = 0x13;
	put16(out + n, (uint16_t)(bytes + 2));
	put16(out + n + 2, (uint16_t)bytes);
	n += 4;
	for (size_t i = 0; i < bytes; ++i) out[n++] = s->bdf[s->bdf_sent + i];
	n += field(out + n, 0x14, s->bdf_sent + bytes == SR_BDF_SIZE, 1);
	put16(out + 5, (uint16_t)(n - 7));
	s->pending = txn;
	return n;
}

int
sr_wifi_configure(struct sr_wifi *s)
{
	/* A pre-existing firmware instance has unknown board/region state. */
	if (s->step != SR_FW_RUNNING || s->pending || !s->msa_indication ||
	    !s->count || s->bdf || s->bdf_sent != SR_BDF_SIZE) return -1;
	s->step = SR_WLAN_CONFIG;
	return 0;
}

static void put32(uint8_t *p, uint32_t v);

/* WCN3990 SNOC wire parameters from Linux ath10k/snoc.c and htc.h.
 * The three variable-length TLVs carry a byte count of records followed
 * by packed little-endian fields. Never transmit native C padding. */
static size_t
snoc_config(struct sr_wifi *s, uint16_t txn, uint8_t *out, size_t cap)
{
	enum { IN = 1, OUT = 2, BOTH = 3, NO_IRQ = 8 };
	/* Indexed by CE. Direction is relative to the application processor. */
	static const struct { uint16_t dir, entries, bytes, flags; } ce[] = {
		{OUT,32,2048,0}, {IN,32,2048,0}, {IN,64,2048,0}, {OUT,32,2048,0},
		{OUT,256,256,NO_IRQ}, {OUT,1024,64,NO_IRQ}, {BOTH,32,16384,0},
		{4,0,0,NO_IRQ}, {IN,32,2048,0}, {IN,32,2048,0}, {IN,32,2048,0}, {IN,32,2048,0}
	};
	/* WMI, control, test, HTT and log. The terminator is part of the TLV. */
	static const struct { uint16_t id; uint8_t dir, pipe; } services[] = {
		{0x104,OUT,3}, {0x104,IN,2}, {0x102,OUT,3}, {0x102,IN,2},
		{0x101,OUT,3}, {0x101,IN,2}, {0x103,OUT,3}, {0x103,IN,2},
		{0x100,OUT,3}, {0x100,IN,2}, {1,OUT,0}, {1,IN,2},
		{0xfe00,OUT,0}, {0xfe00,IN,2}, {0x300,OUT,4}, {0x300,IN,1},
		{0xfe00,OUT,5}, {0x301,IN,9}, {0x302,IN,10}, {0x600,IN,11}, {0,0,0}
	};
	/* First five are source indices, remaining seven are destination indices. */
	static const uint8_t shadow[] = {0,3,4,5,7, 1,2,7,8,9,10,11};
	enum { NC = sizeof(ce)/sizeof(ce[0]), NS = sizeof(services)/sizeof(services[0]),
	       NR = sizeof(shadow), TOTAL = 7+3*4+20*NC+12*NS+4*NR };
	_Static_assert(TOTAL == SR_WLAN_CONFIG_PACKET, "WLFW WLAN_CFG size");
	if (cap < TOTAL) return 0;
	out[0] = 0;
	put16(out+1, txn);
	put16(out+3, message(s->step));
	put16(out+5, TOTAL-7);
	uint8_t *p = out+7;
	p[0] = 0x11; put16(p+1, 1+20*NC); p[3] = NC; p += 4;
	for (unsigned i = 0; i < NC; ++i, p += 20) {
		put32(p, i); put32(p+4, ce[i].dir); put32(p+8, ce[i].entries);
		put32(p+12, ce[i].bytes); put32(p+16, ce[i].flags);
	}
	p[0] = 0x12; put16(p+1, 1+12*NS); p[3] = NS; p += 4;
	for (unsigned i = 0; i < NS; ++i, p += 12) {
		put32(p, services[i].id); put32(p+4, services[i].dir); put32(p+8, services[i].pipe);
	}
	p[0] = 0x13; put16(p+1, 1+4*NR); p[3] = NR; p += 4;
	for (unsigned i = 0; i < NR; ++i, p += 4) {
		put16(p, shadow[i]); put16(p+2, i < 5 ? 0x3c : 0x40);
	}
	s->pending = txn;
	return TOTAL;
}

size_t
sr_wifi_request(struct sr_wifi *s, uint16_t txn, uint8_t *out, size_t capacity)
{
	uint16_t id = message(s->step);
	if (!id || !txn || s->pending || !out) return 0;
	if (s->step == SR_SEND_BDF) return bdf_request(s, txn, out, capacity);
	if (s->step == SR_WLAN_CONFIG) return snoc_config(s, txn, out, capacity);
	uint8_t packet[25] = {0};
	size_t n = 7;
	put16(packet + 1, txn);
	put16(packet + 3, id);
	if (s->step == SR_REGISTER) {
		n += field(packet + n, 0x10, 1, 1);          /* firmware ready */
		n += field(packet + n, 0x13, 1, 1);          /* MSA ready */
		n += field(packet + n, 0x15, 0x4b4e454c, 4); /* ath10k client */
	} else if (s->step == SR_HOST_CAP) {
		n += field(packet + n, 0x10, 0, 4);          /* no userspace daemon */
	} else if (s->step == SR_MSA_INFO) {
		n += field(packet + n, 1, SR_MSA_BASE, 8);
		n += field(packet + n, 2, SR_MSA_SIZE, 4);
	} else if (s->step == SR_CAL_REPORT) {
		n += field(packet + n, 1, 0, 1); /* no saved calibration records */
	} else if (s->step == SR_WLAN_MODE) {
		n += field(packet + n, 1, 0, 4); /* mission mode */
	}
	if (capacity < n) return 0;
	put16(packet + 5, (uint16_t)(n - 7));
	for (size_t i = 0; i < n; ++i) out[i] = packet[i];
	s->pending = txn;
	return n;
}

static int
regions(struct sr_wifi *s, const uint8_t *p, size_t n)
{
	if (!n || !p[0] || p[0] > 2 || n != 1u + 13u * p[0]) return -1;
	s->count = *p++;
	for (unsigned i = 0; i < s->count; ++i, p += 13) {
		uint64_t a = get64(p);
		uint32_t bytes = get32(p + 8);
		if (a < SR_MSA_BASE || !bytes || bytes > SR_MSA_SIZE ||
		    a > SR_MSA_BASE + SR_MSA_SIZE - bytes || p[12] > 1 ||
		    ((a | bytes) & 4095)) return -1;
		if (i && a < s->regions[0].address + s->regions[0].size &&
		    a + bytes > s->regions[0].address) return -1;
		s->regions[i] = (struct sr_msa_region){a, bytes, p[12]};
	}
	return 0;
}

int
sr_wifi_regions_configured(struct sr_wifi *s)
{
	if (s->step != SR_CHECK_REGIONS || !s->count || s->pending) return -1;
	s->step = SR_MSA_READY;
	return 0;
}

int
sr_wifi_receive(struct sr_wifi *s, const uint8_t *p, size_t n)
{
	if (n < 7 || n - 7 != get16(p + 5)) return -1;
	uint16_t id = get16(p + 3);
	if (p[0] == 4 && id == 0x21 && n == 7) {
		/* FW_READY can race the last BDF or calibration response.
		 * Never publish success until both responses have arrived. */
		if (s->step == SR_WAIT_FW) s->step = SR_FW_RUNNING;
		else if (s->step == SR_CAL_REPORT ||
		    (s->step == SR_SEND_BDF && s->pending && bdf_length(s) &&
		    s->bdf_sent + bdf_length(s) == SR_BDF_SIZE)) s->fw_indication = 1;
		else return -1;
		return 0;
	}
	if (p[0] == 4 && id == 0x2b && n == 7) {
		/* The asynchronous indication can straddle either reply. Do not
		 * block CAP on it or start board transfer before both have arrived. */
		if (s->msa_indication) return -1;
		if (s->step == SR_WAIT_MSA) s->step = SR_HAVE_BOARD;
		else if (s->step != SR_CAPABILITIES &&
		    !(s->step == SR_MSA_READY && s->pending)) return -1;
		s->msa_indication = 1;
		return 0;
	}
	if (p[0] != 2 || !s->pending || get16(p + 1) != s->pending ||
	    !id || id != message(s->step)) return -1;
	/* Commit only complete, successful replies. Ignore unknown optional TLVs. */
	struct sr_wifi next = *s;
	if (s->step == SR_CAPABILITIES) {
		next.chip = next.family = 0;
		next.chip_present = next.board_present = 0;
		next.board = 0xff;
	}
	unsigned result = 0, data = 0;
	uint64_t status = 0;
	p += 7;
	n -= 7;
	while (n) {
		if (n < 3) return -1;
		uint8_t tag = p[0];
		unsigned len = get16(p + 1);
		if (len > n - 3) return -1;
		p += 3;
		if (tag == 2) {
			if (result++ || len != 4) return -1;
			/* Older WLFW versions reject only HOST_CAP with QMI
			 * failure / NOT_SUPPORTED. ath10k continues in that case. */
			if (get32(p) && !(s->step == SR_HOST_CAP &&
			    get16(p) == 1 && get16(p + 2) == 94)) return -1;
		} else if (s->step == SR_REGISTER && tag == 0x10) {
			if (data++ || len != 8) return -1;
			status = get64(p);
		} else if (s->step == SR_MSA_INFO && tag == 3) {
			if (data++ || regions(&next, p, len)) return -1;
		} else if (s->step == SR_CAPABILITIES && tag == 0x10) {
			if (next.chip_present || len != 8) return -1;
			next.chip_present = 1;
			next.chip = get32(p);
			next.family = get32(p + 4);
		} else if (s->step == SR_CAPABILITIES && tag == 0x11) {
			if (next.board_present || len != 4) return -1;
			next.board_present = 1;
			next.board = get32(p);
		} else if (tag < 0x10) {
			return -1;
		}
		p += len;
		n -= 3 + len;
	}
	if (!result) return -1;
	switch (s->step) {
	case SR_REGISTER: next.step = status & 2 ? SR_FW_RUNNING : SR_HOST_CAP; break;
	case SR_HOST_CAP: next.step = SR_MSA_INFO; break;
	case SR_MSA_INFO:
		if (!data) return -1;
		next.step = SR_CHECK_REGIONS;
		break;
	case SR_MSA_READY: next.step = SR_CAPABILITIES; break;
	case SR_CAPABILITIES:
		next.step = s->msa_indication ? SR_HAVE_BOARD : SR_WAIT_MSA;
		break;
	case SR_SEND_BDF:
		if (!bdf_length(s)) return -1;
		next.bdf_sent += (uint32_t)bdf_length(s);
		if (next.bdf_sent == SR_BDF_SIZE) {
			next.bdf = NULL;
			next.step = SR_CAL_REPORT;
		}
		break;
	case SR_CAL_REPORT:
		next.step = s->fw_indication ? SR_FW_RUNNING : SR_WAIT_FW;
		break;
	case SR_WLAN_CONFIG: next.step = SR_WLAN_MODE; break;
	case SR_WLAN_MODE: next.step = SR_WAIT_HTC; break;
	default: return -1;
	}
	next.pending = 0;
	*s = next;
	return 0;
}

/* Linux net/qrtr/af_qrtr.c v1 layout, little endian, 4-byte alignment.
 * The remote QRTR node number is supplied by the lower transport. It
 * must not be inferred from the SMEM host number. */
#define SR_CTRL 0xfffffffeu
#define SR_BROADCAST 0xffffffffu
#define SR_WLFW 69u

static int
data_port(uint32_t port)
{
	return port && port != 0xffffu && port < SR_CTRL;
}

static int
control_port(uint32_t port)
{
	return port == SR_CTRL || port == 0xffffu;
}

int
sr_qrtr_init(struct sr_qrtr *q, uint32_t local, uint32_t port, uint32_t peer)
{
	if (local == peer || local == SR_BROADCAST || peer == SR_BROADCAST ||
	    !data_port(port)) return -1;
	*q = (struct sr_qrtr){.local = local, .port = port, .peer = peer};
	return 0;
}

void
sr_qrtr_disconnect(struct sr_qrtr *q)
{
	q->server = q->instance = 0;
	sr_wifi_reset(&q->wifi);
}

int
sr_qrtr_receive(struct sr_qrtr *q, const uint8_t *p, size_t n)
{
	if (!data_port(q->port) || n < 32 || (n & 3) || get32(p) != 1) return SR_QRTR_INVALID;
	uint32_t type = get32(p + 4), src = get32(p + 8), sport = get32(p + 12);
	uint32_t len = get32(p + 20), dst = get32(p + 24), dport = get32(p + 28);
	if (!len || len > n - 32 || n - 32 - len > 3) return SR_QRTR_INVALID;
	if (src != q->peer || (dst != q->local && dst != SR_BROADCAST)) return SR_QRTR_IGNORE;
	p += 32;
	if (type == 1) {
		if (!q->server || q->server != sport || dst != q->local || dport != q->port)
			return SR_QRTR_IGNORE;
		return sr_wifi_receive(&q->wifi, p, len) ? SR_QRTR_INVALID : SR_QRTR_REPLY;
	}
	if (!control_port(sport) || !control_port(dport) || (type != 3 && type != 4 && type != 5))
		return SR_QRTR_IGNORE;
	if (len < 4 || get32(p) != type) return SR_QRTR_INVALID;
	if (type == 3) {
		if (!q->server) return SR_QRTR_IGNORE;
		sr_qrtr_disconnect(q);
		return SR_QRTR_LOST;
	}
	if (len != 20) return SR_QRTR_INVALID;
	uint32_t instance = get32(p + 8), port = get32(p + 16);
	if (get32(p + 4) != SR_WLFW || (instance & 255) != 1 || get32(p + 12) != src)
		return SR_QRTR_IGNORE;
	if (!data_port(port)) return SR_QRTR_INVALID;
	if (type == 4) {
		if (q->server) return SR_QRTR_IGNORE;
		q->server = port;
		q->instance = instance;
		return SR_QRTR_FOUND;
	}
	if (q->server != port || q->instance != instance) return SR_QRTR_IGNORE;
	sr_qrtr_disconnect(q);
	return SR_QRTR_LOST;
}

static void
put32(uint8_t *p, uint32_t v)
{
	put16(p, (uint16_t)v);
	put16(p + 2, (uint16_t)(v >> 16));
}

size_t
sr_qrtr_request(struct sr_qrtr *q, uint16_t txn, uint8_t *p, size_t cap)
{
	if (!q->server || cap < 32) return 0;
	size_t n = sr_wifi_request(&q->wifi, txn, p + 32, (cap - 32) & ~(size_t)3);
	if (!n) return 0;
	put32(p, 1);
	put32(p + 4, 1);
	put32(p + 8, q->local);
	put32(p + 12, q->port);
	put32(p + 16, 0);
	put32(p + 20, (uint32_t)n);
	put32(p + 24, q->peer);
	put32(p + 28, q->server);
	while (n & 3) p[32 + n++] = 0;
	return 32 + n;
}
