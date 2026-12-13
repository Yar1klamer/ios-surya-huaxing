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

size_t
sr_hci_fragment(const struct sr_hci_version *chip, const uint8_t *file,
    size_t size, size_t offset, uint8_t *out, size_t capacity)
{
	if (!supported(chip) || offset >= size || offset % 243 || size < 28 ||
	    size - 4 != (get32(file) >> 8)) return 0;
	if (file[0] == 1) {
		if (size != 230260 || get16(file + 16) != chip->product ||
		    get16(file + 18) != chip->rom || get16(file + 20) != 2 ||
		    chip->patch >= 2) return 0;
	} else if (file[0] != 4 || size != 4710) {
		return 0;
	}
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

size_t
sr_wifi_request(struct sr_wifi *s, uint16_t txn, uint8_t *out, size_t capacity)
{
	uint16_t id = message(s->step);
	if (!id || !txn || s->pending) return 0;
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
	default: return -1;
	}
	next.pending = 0;
	*s = next;
	return 0;
}
