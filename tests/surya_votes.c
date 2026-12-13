/* The hardware table and register array are synthetic. No real clock access. */
#include <assert.h>
#include <stdbool.h>
#include <stdio.h>
#include <string.h>
#include "surya_osm.h"

typedef uintptr_t vm_offset_t;
static uint32_t bank[0x1000 / 4], snapshot[0x1000 / 4];
enum { PER_CORE = 0xbc / 4, FIRST = 0x110 / 4, VOTE = 0x920 / 4, CYCLES = 0x9c0 / 4 };

static void
delay(unsigned usec)
{
	assert(usec == 1000);
	bank[CYCLES] += 1000000;
}

#include "vote.inc"

static void
reset(unsigned per_core)
{
	memset(bank, 0, sizeof(bank));
	bank[0] = 1;
	bank[PER_CORE] = per_core;
	bank[CYCLES] = 0xfffff000u;  /* exercise the wrapping cycle counter */
	const unsigned mult[] = {0, 30, 65, 81, 90, 90};
	for (unsigned i = 1; i < sizeof(mult) / sizeof(mult[0]); ++i)
		bank[FIRST + 8 * i] = 0x40000000u | (6u << 16) | mult[i];
}

static void
unchanged(void)
{
	memcpy(snapshot, bank, sizeof(bank));
	osm_cluster("A55", (uintptr_t)bank, 6, 1248000, true);
	snapshot[CYCLES] = bank[CYCLES];
	assert(!memcmp(snapshot, bank, sizeof(bank)));
}

int
main(void)
{
	reset(1);
	bank[0] = 0;
	unchanged();
	assert(bank[CYCLES] == 0xfffff000u);
	reset(1);
	bank[FIRST + 16] = 0x40010041u; /* single-core-only target */
	unchanged();
	reset(1);
	bank[FIRST + 8] = 0; /* duplicate terminator before target */
	unchanged();
	reset(1);
	bank[FIRST + 16] = 0x40060040u; /* adjacent frequency only */
	unchanged();
	reset(1);
	osm_cluster("A55", (uintptr_t)bank, 6, 1248000, false);
	for (unsigned i = 0; i < 6; ++i) assert(!bank[VOTE + i]);
	puts("BEGIN");
	reset(1);
	bank[VOTE + 2] = 4;
	osm_cluster("A55", (uintptr_t)bank, 6, 1248000, true);
	for (unsigned i = 0; i < 6; ++i) assert(bank[VOTE + i] == (i == 2 ? 4u : 2u));
	assert(!bank[VOTE + 6]);
	reset(0);
	osm_cluster("A76", (uintptr_t)bank, 2, 1555200, true);
	assert(bank[VOTE] == 3 && !bank[VOTE + 1]);
	return 0;
}
