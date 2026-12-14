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

int
sr_wifi_board(struct sr_wifi *s, uint32_t board, const uint8_t *bdf, size_t size)
{
	if (s->step != SR_HAVE_BOARD || s->pending || !bdf ||
	    size != SR_BDF_SIZE || board != s->board) return -1;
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

size_t
sr_wifi_request(struct sr_wifi *s, uint16_t txn, uint8_t *out, size_t capacity)
{
	uint16_t id = message(s->step);
	if (!id || !txn || s->pending) return 0;
	if (s->step == SR_SEND_BDF) return bdf_request(s, txn, out, capacity);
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
		if (s->step == SR_WAIT_MSA) s->step = SR_CAPABILITIES;
		else if (s->step == SR_MSA_READY && s->pending) s->msa_indication = 1;
		else return -1;
		return 0;
	}
	if (p[0] != 2 || !s->pending || get16(p + 1) != s->pending ||
	    !id || id != message(s->step)) return -1;
	/* Commit only complete, successful replies. Ignore unknown optional TLVs. */
	struct sr_wifi next = *s;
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
			if (result++ || len != 4 || get32(p)) return -1;
		} else if (s->step == SR_REGISTER && tag == 0x10) {
			if (data++ || len != 8) return -1;
			status = get64(p);
		} else if (s->step == SR_MSA_INFO && tag == 3) {
			if (data++ || regions(&next, p, len)) return -1;
		} else if (s->step == SR_CAPABILITIES && tag == 0x11) {
			if (data++ || len != 4) return -1;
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
	case SR_MSA_READY: next.step = s->msa_indication ? SR_CAPABILITIES : SR_WAIT_MSA; break;
	case SR_CAPABILITIES:
		if (!data) return -1;
		next.step = SR_HAVE_BOARD;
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
