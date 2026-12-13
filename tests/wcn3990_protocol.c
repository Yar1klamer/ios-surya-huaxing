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
reject(struct sr_wifi *s, const uint8_t *p, size_t n)
{
	unsigned char before[sizeof(*s)];
	memcpy(before, s, sizeof(*s));
	assert(sr_wifi_receive(s, p, n) < 0 && !memcmp(before, s, sizeof(*s)));
}

static void
wifi(int early)
{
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
	assert(!sr_wifi_receive(&s, ok, sizeof(ok)));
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
	assert(!sr_wifi_request(&s, 4, packet, sizeof(packet)));
	assert(!sr_wifi_regions_configured(&s));
	assert(sr_wifi_request(&s, 4, packet, sizeof(packet)) == 7 && packet[3] == 0x2e);
	ok[1] = 4;
	ok[3] = 0x2e;
	if (early) assert(!sr_wifi_receive(&s, indication, sizeof(indication)));
	assert(!sr_wifi_receive(&s, ok, sizeof(ok)));
	if (!early) {
		assert(s.step == SR_WAIT_MSA && !sr_wifi_request(&s, 5, packet, sizeof(packet)));
		assert(!sr_wifi_receive(&s, indication, sizeof(indication)));
	}
	assert(sr_wifi_request(&s, 5, packet, sizeof(packet)) == 7 && packet[3] == 0x24);
	uint8_t cap[] = {2,5,0,0x24,0,14,0, 2,4,0,0,0,0,0, 0x11,4,0,0x2a,0,0,0};
	assert(!sr_wifi_receive(&s, cap, sizeof(cap)));
	assert(s.step == SR_HAVE_BOARD && s.board == 0x2a);
}

int
main(int argc, char **argv)
{
	uint8_t event[24] = {4,255,14,0,2,10,0,0,0,1,0,1,2,20,2,1,64,4,14,4,1,0,0,0};
	static uint8_t patch[230260] = {1,0x70,0x83,3, [16]=10, [18]=1, [19]=2, [20]=2};
	static uint8_t nv[4710] = {4,0x62,0x12,0};
	if (argc == 4) {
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
	} else assert(argc == 1);
	struct sr_hci_version chip = {0};
	hci_version(event, &chip);
	fragment(&chip, patch, sizeof(patch));
	fragment(&chip, nv, sizeof(nv));
	wifi(0);
	wifi(1);
	puts("WCN3990 protocol checks passed");
	return 0;
}
