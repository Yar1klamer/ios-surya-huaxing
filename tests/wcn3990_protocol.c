#include "transport.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>

static void
hci_version(const uint8_t *event, struct sr_hci_version *chip)
{
	uint8_t q[5];
	assert(!sr_hci_query(q, 4));
	assert(sr_hci_query(q, sizeof(q)) == 5 && !memcmp(q, "\1\0\xfc\1\x19", 5));
	for (size_t split = 0; split < 17; ++split) {
		struct sr_hci_reader r = {0};
		size_t used;
		assert(sr_hci_receive(&r, event, split, &used, chip) == 0 && used == split);
		assert(sr_hci_receive(&r, event + split, 24 - split, &used, chip) == 1);
		assert(used == 17 - split && !r.used && chip->patch == 1);
	}
	uint8_t bad[17];
	struct sr_hci_reader r = {0};
	for (unsigned i = 0; i < 17; ++i) {
		if (i == 9 || i == 10) continue;
		size_t used;
		memcpy(bad, event, 17);
		bad[i] ^= 1;
		assert(sr_hci_receive(&r, bad, sizeof(bad), &used, chip) < 0 && !r.used);
	}
}

static void
check_addr(const struct sr_hci_version *chip, const uint8_t *nvm, size_t size)
{
	struct sr_addr_check c = {0};
	uint8_t q[4], event[14] = {4, 14, 10, 1, 9, 0x10, 0, [13] = 0x04};
	size_t used;
	assert(!sr_hci_read_addr(&c, chip, nvm, size, q, 3));
	assert(!sr_hci_read_addr(&c, chip, nvm, size - 1, q, 4));
	assert(sr_hci_addr_event(&c, event, 13, &used) == SR_ADDR_ERROR && !used);
	for (int split = 0; split < 13; ++split) {
		assert(sr_hci_read_addr(&c, chip, nvm, size, q, 4) == 4);
		assert(!memcmp(q, "\1\11\20\0", 4));
		assert(!sr_hci_read_addr(&c, chip, nvm, size, q, 4));
		memcpy(event + 7, c.reference, 6);
		event[3] = (uint8_t)split;
		assert(sr_hci_addr_event(&c, event, split, &used) == SR_ADDR_PENDING);
		assert(used == (size_t)split);
		assert(sr_hci_addr_event(&c, event + split, 14 - split, &used) == SR_ADDR_NVM_DEFAULT);
		assert(used == (size_t)(13 - split) && !c.reference && !c.used);
	}
	for (int i = 0; i < 7; ++i) {
		if (i == 3) continue;
		event[i] ^= 1;
		assert(sr_hci_read_addr(&c, chip, nvm, size, q, 4) == 4);
		assert(sr_hci_addr_event(&c, event, 14, &used) == SR_ADDR_ERROR);
		assert(used == (size_t)i + 1 && !c.reference);
		event[i] ^= 1;
	}
	for (unsigned i = 0; i < 3; ++i) {
		assert(sr_hci_read_addr(&c, chip, nvm, size, q, 4) == 4);
		if (i == 0) event[12] ^= 1;
		else memset(event + 7, i == 1 ? 0 : 0xff, 6);
		enum sr_addr_result result = i == 0 ? SR_ADDR_DISTINCT :
		    i == 1 ? SR_ADDR_ZERO : SR_ADDR_ERASED;
		assert(sr_hci_addr_event(&c, event, 14, &used) == result && used == 13);
	}
	uint8_t malformed[4710];
	assert(size == sizeof(malformed));
	for (unsigned i = 4; i < 12; ++i) {
		memcpy(malformed, nvm, size);
		malformed[i] ^= 0x80;
		assert(!sr_hci_read_addr(&c, chip, malformed, size, q, 4));
	}
}

static void
fragment(const struct sr_hci_version *chip, const uint8_t *file, size_t size)
{
	uint8_t packet[249];
	assert(!sr_hci_fragment(chip, file, size, 1, packet, sizeof(packet)));
	assert(!sr_hci_fragment(chip, file, size, 0, packet, 248));
	assert(!sr_hci_fragment(chip, file, size - 1, 0, packet, sizeof(packet)));
	size_t off = 0, segments = 0;
	while (off < size) {
		size_t n = sr_hci_fragment(chip, file, size, off, packet, sizeof(packet));
		assert(n > 6 && n <= 249 && n == 6u + packet[5] && packet[3] == n - 4);
		assert(packet[0] == 1 && packet[1] == 0 && packet[2] == 0xfc && packet[4] == 0x1e);
		assert(packet[5] <= size - off && !memcmp(packet + 6, file + off, n - 6));
		off += n - 6;
		++segments;
	}
	assert(off == size && segments == (size + 242) / 243);
	printf("HCI file bytes %zu, fragments %zu\n", size, segments);
}

static void
transfer(const struct sr_hci_version *chip, const uint8_t *file, size_t size, unsigned mode)
{
	struct sr_hci_transfer x = {0};
	uint8_t frame[249];
	uint8_t ack[] = {4,0xff,3,0,4,0,4,0x0e,4,1,0,0xfc,0,0x55};
	assert(!sr_hci_start(&x, chip, file, size) && x.mode == mode);
	assert(sr_hci_start(&x, chip, file, size) < 0);
	assert(!sr_hci_next(&x, frame, 248) && x.stage == SR_HCI_READY);
	unsigned sent = 0, responses = 0;
	while (x.stage != SR_HCI_DONE) {
		size_t n = sr_hci_next(&x, frame, sizeof(frame));
		assert(n > 6 && n <= 249 && !memcmp(frame + 6, file + sent, n - 6));
		assert(!sr_hci_next(&x, frame, sizeof(frame)));
		struct sr_hci_transfer bad = x;
		assert(sr_hci_sent(&bad, n - 1) < 0 && bad.stage == SR_HCI_FAILED && !bad.file);
		assert(!sr_hci_sent(&x, n));
		sent += (unsigned)n - 6;
		if (mode && sent < size) {
			assert(x.stage == SR_HCI_READY && x.offset == sent);
			continue;
		}
		assert(x.stage == SR_HCI_VENDOR && !sr_hci_next(&x, frame, sizeof(frame)));
		++responses;
		size_t total = mode ? 6 : 13, used;
		for (size_t split = 0; split < total; ++split) {
			bad = x;
			ack[split] ^= 1;
			assert(sr_hci_ack(&bad, ack, total, &used) < 0 && used == split + 1);
			assert(bad.stage == SR_HCI_FAILED && !bad.file);
			ack[split] ^= 1;
			bad = x;
			assert(!sr_hci_ack(&bad, ack, split, &used) && used == split);
			assert(sr_hci_ack(&bad, ack + split, sizeof(ack)-split, &used) == 1);
			assert(used == total - split && bad.offset == sent);
		}
		if (responses % 2 == 0) ack[11] = 0;
		assert(sr_hci_ack(&x, ack, sizeof(ack), &used) == 1 && used == total);
		ack[11] = 0xfc;
		assert(x.offset == sent);
	}
	assert(!x.file && sent == size && responses == (mode ? 1u : (size+242)/243));
	assert(!sr_hci_next(&x, frame, sizeof(frame)));
}

static void
reject(struct sr_wifi *s, const uint8_t *p, size_t n)
{
	unsigned char before[sizeof(*s)];
	memcpy(before, s, sizeof(*s));
	assert(sr_wifi_receive(s, p, n) < 0 && !memcmp(before, s, sizeof(*s)));
}

static void
wifi(int order, const uint8_t *board, const uint8_t *hash, const uint8_t *generic_hash)
{
	int early = order == 0;
	struct sr_wifi s = {0};
	uint8_t packet[25];
	const uint8_t reg[] = {0,1,0,0x20,0,15,0, 0x10,1,0,1, 0x13,1,0,1,
	    0x15,4,0,0x4c,0x45,0x4e,0x4b};
	const uint8_t msa[] = {0,3,0,0x2d,0,18,0, 1,8,0,0,0,0x50,0x97,0,0,0,0,
	    2,4,0,0,0,0x10,0};
	uint8_t ok[] = {2,1,0,0x20,0,7,0, 2,4,0,0,0,0,0};
	const uint8_t indication[] = {4,0,0,0x2b,0,0,0};
	assert(!sr_wifi_request(&s, 1, packet, 21) && !s.pending);
	assert(sr_wifi_request(&s, 1, packet, sizeof(packet)) == sizeof(reg));
	assert(!memcmp(packet, reg, sizeof(reg)));
	assert(!sr_wifi_request(&s, 2, packet, sizeof(packet)));
	reject(&s, indication, sizeof(indication));
	ok[10] = 1;
	reject(&s, ok, sizeof(ok));
	ok[10] = 0;
	assert(!sr_wifi_receive(&s, ok, sizeof(ok)));
	assert(sr_wifi_request(&s, 2, packet, sizeof(packet)) == 14);
	assert(!memcmp(packet, "\0\2\0\x34\0\7\0\x10\4\0\0\0\0\0", 14));
	reject(&s, ok, sizeof(ok));
	ok[1] = 2;
	ok[3] = 0x34;
	ok[10] = 1;
	ok[12] = 93;
	reject(&s, ok, sizeof(ok));
	ok[12] = 94;
	if (!early) ok[10] = ok[12] = 0;
	assert(!sr_wifi_receive(&s, ok, sizeof(ok)));
	ok[10] = ok[12] = 0;
	assert(sr_wifi_request(&s, 3, packet, sizeof(packet)) == sizeof(msa));
	assert(!memcmp(packet, msa, sizeof(msa)));
	uint8_t rsp[] = {2,3,0,0x2d,0,37,0, 2,4,0,0,0,0,0, 3,27,0,2,
	    0,0,0x50,0x97,0,0,0,0, 0,0,8,0,1,
	    0,0,0x58,0x97,0,0,0,0, 0,0,8,0,0};
	for (size_t i = 0; i < sizeof(rsp); ++i) reject(&s, rsp, i);
	for (unsigned i = 0; i < 256; ++i) {
		rsp[33] = (uint8_t)i;
		if (i != 0x58) reject(&s, rsp, sizeof(rsp));
	}
	rsp[33] = 0x58;
	rsp[30] = 2;
	reject(&s, rsp, sizeof(rsp));
	rsp[30] = 1;
	assert(!sr_wifi_receive(&s, rsp, sizeof(rsp)));
	assert(s.count == 2 && s.step == SR_CHECK_REGIONS && !s.pending);
	assert(s.regions[0].secure && s.regions[1].address == 0x97580000);
	/* Also replay Surya's reported 16 KiB + remaining 1008 KiB map. */
	if (early) {
		struct sr_wifi real = {.step=SR_MSA_INFO, .pending=3};
		rsp[27] = 0x40; rsp[28] = 0;
		rsp[32] = 0x40; rsp[33] = 0x50;
		rsp[40] = 0xc0; rsp[41] = 0x0f;
		assert(!sr_wifi_receive(&real, rsp, sizeof(rsp)));
		assert(real.regions[0].size == 0x4000 && real.regions[1].address == 0x97504000 &&
		    real.regions[1].size == 0xfc000 && !real.regions[1].secure);
		s = real;
	}
	assert(!sr_wifi_request(&s, 4, packet, sizeof(packet)));
	assert(!sr_wifi_regions_configured(&s));
	assert(sr_wifi_request(&s, 4, packet, sizeof(packet)) == 7 && packet[3] == 0x2e);
	ok[1] = 4;
	ok[3] = 0x2e;
	if (early) assert(!sr_wifi_receive(&s, indication, sizeof(indication)));
	assert(!sr_wifi_receive(&s, ok, sizeof(ok)));
	assert(s.step == SR_CAPABILITIES);
	if (order == 1) assert(!sr_wifi_receive(&s, indication, sizeof(indication)));
	assert(sr_wifi_request(&s, 5, packet, sizeof(packet)) == 7 && packet[3] == 0x24);
	if (order == 2) assert(!sr_wifi_receive(&s, indication, sizeof(indication)));
	uint8_t cap[43] = {2,5,0,0x24,0,25,0, 2,4,0,0,0,0,0,
	    0x10,8,0,0x14,2,3,0,1,0x40,0,0, 0x11,4,0,0xff,0,0,0};
	memcpy(cap+32, cap+14, 11);
	cap[5] = 36;
	reject(&s, cap, 43);
	memcpy(cap+32, cap+25, 7);
	cap[5] = 32;
	reject(&s, cap, 39);
	cap[5] = 25;
	cap[15] = 7;
	reject(&s, cap, 32);
	cap[15] = 8;
	if (order == 0 || order == 3) cap[5] = 18;
	assert(!sr_wifi_receive(&s, cap, 7+cap[5]));
	if (order == 3) {
		assert(s.step == SR_WAIT_MSA && !sr_wifi_board_name(&s));
		assert(!sr_wifi_request(&s, 6, packet, sizeof(packet)));
		assert(!sr_wifi_receive(&s, indication, sizeof(indication)));
	}
	reject(&s, indication, sizeof(indication));
	assert(s.step == SR_HAVE_BOARD && s.board == 0xff && s.chip == 0x30214 && s.family == 0x4001);
	assert(s.board_present == (order == 1 || order == 2));
	assert(!strcmp(sr_wifi_board_name(&s), "bdf_j20g.bin"));
	struct sr_wifi other = s;
	other.chip = 0x140;
	assert(!sr_wifi_board_name(&other) && sr_wifi_board(&other, board, SR_BDF_SIZE, hash) < 0);
	other = s; other.family = 0;
	assert(!sr_wifi_board_name(&other));
	other = s; other.board = 42;
	assert(!sr_wifi_board_name(&other));
	other = s; other.chip_present = 0;
	assert(!sr_wifi_board_name(&other));
	static uint8_t wire[SR_BDF_PACKET + 1];
	const uint8_t ready[] = {4,0,0,0x21,0,0,0};
	assert(sr_wifi_board(&s, board, SR_BDF_SIZE, generic_hash) < 0);
	assert(sr_wifi_board(&s, board, SR_BDF_SIZE, NULL) < 0);
	assert(sr_wifi_board(&s, NULL, SR_BDF_SIZE, hash) < 0);
	assert(sr_wifi_board(&s, board, SR_BDF_SIZE - 1, hash) < 0);
	assert(!sr_wifi_board(&s, board, SR_BDF_SIZE, hash));
	assert(sr_wifi_board(&s, board, SR_BDF_SIZE, hash) < 0);
	struct sr_wifi restart = s;
	assert(sr_wifi_request(&restart, 9, wire, sizeof(wire)));
	sr_wifi_reset(&restart);
	assert(!restart.pending && !restart.bdf && !restart.count && restart.step == SR_REGISTER);
	for (unsigned i = 0; i < 5; ++i) {
		unsigned offset = i * 6144, bytes = i == 4 ? 1752 : 6144;
		assert(s.step == SR_SEND_BDF && s.bdf_sent == offset);
		memset(wire, 0x5a, sizeof(wire));
		assert(!sr_wifi_request(&s, 6+i, wire, 40+bytes) && !s.pending && wire[0] == 0x5a);
		size_t n = sr_wifi_request(&s, 6+i, wire, 41+bytes);
		assert(n == 41+bytes && wire[n] == 0x5a && wire[0] == 0 && wire[1] == 6+i);
		assert(wire[3] == 0x25 && wire[5] + 256u*wire[6] == n-7);
		assert(!memcmp(wire+7, "\1\1\0\1\x10\4\0\0\0\0\0\x11\4\0\xd8\x66\0\0\x12\4\0", 21));
		assert(wire[28] == i && wire[32] == 0x13 && wire[33] + 256u*wire[34] == bytes+2);
		assert(wire[35] + 256u*wire[36] == bytes && !memcmp(wire+37, board+offset, bytes));
		assert(!memcmp(wire+n-4, "\x14\1\0", 3) && wire[n-1] == (i == 4));
		assert(!sr_wifi_request(&s, 6+i, wire, sizeof(wire)));
		if (i < 4) reject(&s, ready, sizeof(ready));
		else if (early) assert(!sr_wifi_receive(&s, ready, sizeof(ready)));
		reject(&s, ok, sizeof(ok));
		ok[1] = (uint8_t)(6+i);
		ok[3] = 0x25;
		ok[10] = 1;
		reject(&s, ok, sizeof(ok));
		ok[10] = 0;
		assert(!sr_wifi_receive(&s, ok, sizeof(ok)));
		reject(&s, ok, sizeof(ok));
	}
	assert(s.step == SR_CAL_REPORT && !s.bdf && s.bdf_sent == SR_BDF_SIZE);
	assert(sr_wifi_request(&s, 11, packet, sizeof(packet)) == 11);
	assert(!memcmp(packet, "\0\x0b\0\x26\0\4\0\1\1\0\0", 11));
	ok[1] = 11;
	ok[3] = 0x26;
	ok[10] = 1; ok[12] = 94;
	reject(&s, ok, sizeof(ok));
	ok[10] = ok[12] = 0;
	assert(!sr_wifi_receive(&s, ok, sizeof(ok)));
	if (!early) {
		assert(s.step == SR_WAIT_FW);
		assert(!sr_wifi_receive(&s, ready, sizeof(ready)));
	}
	assert(s.step == SR_FW_RUNNING);
	reject(&s, ready, sizeof(ready));
	/* No implicit transition from FW_READY to radio configuration. */
	assert(!sr_wifi_request(&s, 12, wire, sizeof(wire)));
	struct sr_wifi hot = {.step=SR_FW_RUNNING};
	assert(sr_wifi_configure(&hot) < 0);
	assert(!sr_wifi_configure(&s) && sr_wifi_configure(&s) < 0);
	assert(!sr_wifi_request(&s, 12, NULL, sizeof(wire)));
	struct sr_qrtr q = {.local=7, .port=42, .peer=9, .server=99, .wifi=s};
	memset(wire, 0x5a, sizeof(wire));
	for (unsigned i = 0; i < 592; ++i)
		assert(!sr_qrtr_request(&q, 12, wire, i) && !q.wifi.pending && wire[32] == 0x5a);
	assert(sr_qrtr_request(&q, 12, wire, 592) == 592);
	assert(wire[591] == 0 && wire[592] == 0x5a && wire[20]+256*wire[21] == SR_WLAN_CONFIG_PACKET);
	uint8_t *cfg = wire+32;
	assert(!memcmp(cfg, "\0\x0c\0\x23\0\x28\2\x11\xf1\0\x0c", 11));
	for (unsigned i = 0; i < 12; i++) assert(cfg[11+20*i] == i);
	assert(!memcmp(cfg+251, "\x12\xfd\0\x15", 4));
	assert(!memcmp(cfg+255+12*8, "\0\1\0\0\2\0\0\0\3\0\0\0", 12));
	assert(!memcmp(cfg+255+12*9, "\0\1\0\0\1\0\0\0\2\0\0\0", 12));
	assert(!memcmp(cfg+507, "\x13\x31\0\x0c\0\0\x3c\0", 8));
	assert(!memcmp(cfg+555, "\x0b\0\x40\0", 4));
	s = q.wifi;
	sr_qrtr_disconnect(&q);
	assert(!q.wifi.bdf_sent && !q.wifi.pending && !q.wifi.chip_present);
	ok[1] = 12; ok[3] = 0x23;
	ok[10] = 1; ok[12] = 94;
	reject(&s, ok, sizeof(ok));
	ok[10] = ok[12] = 0;
	assert(!sr_wifi_receive(&s, ok, sizeof(ok)) && s.step == SR_WLAN_MODE);
	assert(sr_wifi_request(&s, 13, packet, sizeof(packet)) == 14);
	assert(!memcmp(packet, "\0\x0d\0\x22\0\7\0\1\4\0\0\0\0\0", 14));
	reject(&s, ok, sizeof(ok));
	ok[1] = 13; ok[3] = 0x22;
	assert(!sr_wifi_receive(&s, ok, sizeof(ok)) && s.step == SR_WAIT_HTC);
	assert(!sr_wifi_request(&s, 14, wire, sizeof(wire)) && sr_wifi_configure(&s) < 0);
}

static void
route(void)
{
	struct sr_qrtr q = {0};
	assert(sr_qrtr_init(&q, 7, 42, 7) < 0);
	assert(sr_qrtr_init(&q, 7, 0xffff, 9) < 0);
	assert(!sr_qrtr_init(&q, 7, 42, 9));
	uint8_t announce[52] = {1,0,0,0,4,0,0,0,9,0,0,0,254,255,255,255,
	    0,0,0,0,20,0,0,0,255,255,255,255,254,255,255,255,
	    4,0,0,0,69,0,0,0,1,2,0,0,9,0,0,0,99,0,0,0};
	uint8_t wire[57];
	assert(!sr_qrtr_request(&q, 1, wire, sizeof(wire)));
	for (size_t i = 0; i < sizeof(announce); ++i) {
		assert(sr_qrtr_receive(&q, announce, i) == SR_QRTR_INVALID && !q.server);
	}
	unsigned fields[] = {8,36,40,44};
	for (unsigned i = 0; i < 4; ++i) {
		++announce[fields[i]];
		assert(sr_qrtr_receive(&q, announce, 52) == SR_QRTR_IGNORE && !q.server);
		--announce[fields[i]];
	}
	assert(sr_qrtr_receive(&q, announce, 52) == SR_QRTR_FOUND && q.server == 99);
	assert(sr_qrtr_receive(&q, announce, 52) == SR_QRTR_IGNORE);
	memset(wire, 0x7f, sizeof(wire));
	assert(!sr_qrtr_request(&q, 3, wire, 55) && !q.wifi.pending);
	assert(sr_qrtr_request(&q, 3, wire, 56) == 56 && q.wifi.pending == 3);
	assert(wire[0] == 1 && wire[4] == 1 && wire[8] == 7 && wire[12] == 42 &&
	    wire[20] == 22 && wire[24] == 9 && wire[28] == 99 && wire[33] == 3 &&
	    wire[54] == 0 && wire[55] == 0 && wire[56] == 0x7f);
	uint8_t reply[48] = {1,0,0,0,1,0,0,0,9,0,0,0,98,0,0,0,
	    0,0,0,0,14,0,0,0,7,0,0,0,42,0,0,0,2,3,0,0x20,0,7,0,2,4,0};
	assert(sr_qrtr_receive(&q, reply, sizeof(reply)) == SR_QRTR_IGNORE && q.wifi.pending);
	reply[12] = 99;
	reply[20] = 17;
	assert(sr_qrtr_receive(&q, reply, sizeof(reply)) == SR_QRTR_INVALID && q.wifi.pending);
	reply[20] = 14;
	assert(sr_qrtr_receive(&q, reply, sizeof(reply)) == SR_QRTR_REPLY && !q.wifi.pending);
	assert(q.wifi.step == SR_HOST_CAP && sr_qrtr_request(&q, 4, wire, 56));
	announce[4] = announce[32] = 5;
	announce[48] = 100;
	assert(sr_qrtr_receive(&q, announce, 52) == SR_QRTR_IGNORE && q.wifi.pending);
	announce[48] = 99;
	assert(sr_qrtr_receive(&q, announce, 52) == SR_QRTR_LOST);
	assert(!q.server && !q.wifi.pending && q.wifi.step == SR_REGISTER);
	announce[4] = announce[32] = 4;
	assert(sr_qrtr_receive(&q, announce, 52) == SR_QRTR_FOUND);
	announce[4] = announce[32] = 3;
	announce[20] = 4;
	assert(sr_qrtr_receive(&q, announce, 36) == SR_QRTR_LOST && !q.server);
}

int
main(int argc, char **argv)
{
	uint8_t event[24] = {4,255,14,0,2,10,0,0,0,1,0,1,2,20,2,1,64,4,14,4,1,0,0,0};
	static uint8_t patch[230260] = {1,0x70,0x83,3, [14]=3, [16]=10, [18]=1, [19]=2, [20]=2};
	static uint8_t nv[4710] = {4,0x62,0x12,0,2,18,0,0,2,0,6,0,
	    [20]=1,2,3,4,5,6,3,0x48,0x12,0};
	static uint8_t boards[2][SR_BDF_SIZE];
	for (unsigned i = 0; i < SR_BDF_SIZE; ++i) boards[0][i] = (uint8_t)(i ^ (i >> 8));
	uint8_t hashes[2][32] = {{0}, {
	    0x69,0x27,0xdf,0x83,0x5c,0x8b,0xe6,0x70,0x12,0xd3,0xf2,0xc1,0x90,0xeb,0x79,0xc6,
	    0x2b,0xb6,0x33,0x6d,0x10,0x45,0x4f,0xe6,0x45,0xae,0x7f,0xd0,0x90,0x34,0x58,0x6d}};
	if (argc == 8) {
		FILE *fp = fopen(argv[1], "r");
		assert(fp);
		for (unsigned i = 0; i < sizeof(event); ++i) assert(fscanf(fp, "%hhx", event + i) == 1);
		fclose(fp);
		fp = fopen(argv[2], "rb");
		assert(fp && fread(patch, 1, sizeof(patch), fp) == sizeof(patch) && fgetc(fp) == EOF);
		fclose(fp);
		fp = fopen(argv[3], "rb");
		assert(fp && fread(nv, 1, sizeof(nv), fp) == sizeof(nv) && fgetc(fp) == EOF);
		fclose(fp);
		for (unsigned i = 0; i < 2; ++i) {
			fp = fopen(argv[4 + i], "rb");
			assert(fp && fread(boards[i], 1, SR_BDF_SIZE, fp) == SR_BDF_SIZE && fgetc(fp) == EOF);
			fclose(fp);
			assert(strlen(argv[6+i]) == 64);
			for (unsigned j = 0; j < 32; ++j)
				assert(sscanf(argv[6+i] + 2*j, "%2hhx", &hashes[i][j]) == 1);
		}
	} else assert(argc == 1);
	struct sr_hci_version chip = {0};
	hci_version(event, &chip);
	check_addr(&chip, nv, sizeof(nv));
	fragment(&chip, patch, sizeof(patch));
	fragment(&chip, nv, sizeof(nv));
	transfer(&chip, patch, sizeof(patch), 3);
	transfer(&chip, nv, sizeof(nv), 0);
	patch[14] = 1;
	struct sr_hci_transfer x = {0};
	assert(sr_hci_start(&x, &chip, patch, sizeof(patch)) < 0 && x.stage == SR_HCI_IDLE);
	for (int i = 0; i < 4; ++i) wifi(i, boards[1], hashes[1], hashes[0]);
	route();
	puts("WCN3990 protocol checks passed");
	return 0;
}
