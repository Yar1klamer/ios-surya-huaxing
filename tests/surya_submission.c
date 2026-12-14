/* Host-only register model. No real GPU, DMA, firmware or system memory access. */
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include "ArmSmmu4KProgram.h"

typedef uintptr_t vm_offset_t;
typedef uint64_t addr64_t;
typedef uint32_t ppnum_t;
typedef void *DTEntry;
#include "surya_gpu_core.h"
struct surya_unixnu_smmu_report {
	unsigned stage, code, cb_offset, id0, id2;
};
#define SURYA_DT_USER_SID 0
#define SURYA_DT_USER_CB_OFFSET 0x8000
#define SURYA_DT_SMMU_PA 0x5040000
#define SURYA_DT_SMMU_SIZE 0x10000
#define PAGE_SIZE 16384
#define KERN_SUCCESS 0
#define kSuccess 0
#define SecureDTLookupEntry(x,y,z) (*(z)=firmware, 0)
#define SecureDTGetProperty(a,b,c,d) ((void)(a), *(c)=firmware, *(d)=sizeof(firmware), 0)
#define kmem_alloc_contig(a,b,c,...) allocate(b,c)
#define pmap_find_phys(a,b) page(b)
#define ptoa_64(x) ((uint64_t)(x) << 14)
#define ml_io_map(pa,bytes) register_base()
#define delay(us) ((void)0)
#define stage1(g,r) ((void)0)

static uint32_t regs[0x4000 / 4], smmu[0x10000 / 4], firmware[32136 / 4];
static vm_offset_t register_base(void) { return (vm_offset_t)smmu; }
static uint32_t buffer[0x20000 / 4], guard[16384 / 4];
static uint64_t tables[16384 / 8];
static unsigned allocated, submits, starts, stops;
static enum { NORMAL, STALL, FAULT, DROP_WRITE, STRAY_WRITE, OCCUPIED, BAD_BASE, BUSY,
              PRE_FAULT, CP_ERROR, FINAL_FAULT, START_IRQ, START_HW, START_CB, START_GLOBAL,
              OLD_RPTR, OLD_WPTR, SHORT_BATCH, BATCH_FAULT, BATCH_STALL } test;
static int ram, writable, user_root;

static int
PE_parse_boot_argn(const char *name, void *dest, int len)
{
	if (!strcmp(name, "rd")) {
		assert(len >= 9);
		strcpy(dest, user_root ? "ufsroot0" : "md0");
		return 1;
	}
	assert(len == sizeof(int));
	if (!strcmp(name, "suryabench")) *(int *)dest = ram;
	else if (!strcmp(name, "ufsrw")) *(int *)dest = writable;
	else return 0;
	return 1;
}

static int
allocate(vm_offset_t *p, size_t bytes)
{
	assert(allocated < 3 && bytes == (allocated ? 16384 : sizeof(buffer)));
	*p = allocated == 0 ? (uintptr_t)buffer : allocated == 1 ? (uintptr_t)tables : (uintptr_t)guard;
	memset((void *)*p, 0, bytes);
	allocated++;
	return 0;
}

static ppnum_t
page(uintptr_t p)
{
	assert(p == (uintptr_t)buffer || p == (uintptr_t)tables || p == (uintptr_t)guard);
	return p == (uintptr_t)buffer ? 0x40000 : p == (uintptr_t)tables ? 0x50000 : 0x60000;
}

static int
read32(void *ctx, size_t off, uint32_t *v)
{
	assert(ctx == smmu && !(off & 3) && off <= sizeof(smmu) - 4);
	*v = smmu[off / 4];
	return 0;
}

static int
write32(void *ctx, size_t off, uint32_t v)
{
	assert(ctx == smmu && !(off & 3) && off <= sizeof(smmu) - 4);
	if (off == 0x8058) smmu[off / 4] &= ~(v & 0xc00001feu);
	else smmu[off / 4] = v;
	return 0;
}

static int
read64(void *ctx, size_t off, uint64_t *v)
{
	assert(ctx == smmu && !(off & 7) && off <= sizeof(smmu) - 8);
	memcpy(v, smmu + off / 4, 8);
	return 0;
}

static int
write64(void *ctx, size_t off, uint64_t v)
{
	assert(ctx == smmu && !(off & 7) && off <= sizeof(smmu) - 8);
	memcpy(smmu + off / 4, &v, 8);
	return 0;
}

static int barrier(void *ctx) { return ctx != smmu; }
static void
surya_unixnu_smmu_io(vm_offset_t base, ArmSmmu4KIo *io)
{
	*io = (ArmSmmu4KIo){(void *)base, sizeof(smmu), read32, read64, write32, write64, barrier};
}

static void core_wr(vm_offset_t base, uint32_t offset, uint32_t value);
static uint32_t
core_rd(vm_offset_t base, uint32_t offset)
{
	assert(base == (uintptr_t)regs && offset < sizeof(regs) && !(offset & 3));
	return regs[offset / 4];
}

#define printf(...) ((void)0)
#include "stage.inc"
#undef printf

static uint64_t
leaf(uint32_t addr)
{
	uint64_t root = ptoa_64(page((uintptr_t)tables)), next = root;
	for (int shift = 30; shift >= 12; shift -= 9) {
		assert(next >= root && next - root < sizeof(tables));
		uint64_t d = tables[(next - root) / 8 + ((addr >> shift) & 511)];
		if (!d || shift == 12) return d;
		assert((d & 3) == 3);
		next = d & ~4095ull;
	}
	return 0;
}

static unsigned
parity(unsigned bits)
{
	unsigned p = 0;
	for (; bits; bits >>= 1) p ^= bits & 1;
	return p;
}

static void
core_wr(vm_offset_t base, uint32_t offset, uint32_t value)
{
	assert(base == (uintptr_t)regs && offset < sizeof(regs) && !(offset & 3));
	regs[offset / 4] = (test == BAD_BASE && offset == CP_RB_BASE) ? 0 : value;
	if (test == PRE_FAULT && offset == CP_RB_CNTL) smmu[0x8058 / 4] |= 2;
	if (offset == CP_SQE_CNTL) {
		if (value) {
			++starts;
			if (test == START_IRQ) regs[CP_INTERRUPT_STATUS/4] = 0x80;
			if (test == START_HW) regs[CP_HW_FAULT/4] = 1;
			if (test == START_CB) smmu[0x8058/4] |= 8;
			if (test == START_GLOBAL) smmu[0x48/4] = 1;
			if (test == OLD_RPTR) regs[CP_RB_RPTR/4] = 9;
			if (test == OLD_WPTR) regs[CP_RB_WPTR/4] = 9;
			assert((smmu[0x8000 / 4] & 1) && smmu[0x800 / 4] == 0x80000000u);
			assert(!smmu[0xc00 / 4] && smmu[0xc04 / 4] == 0x200ff);
			assert(!memcmp(buffer, firmware + 1, sizeof(firmware) - 4));
			assert(regs[CP_SQE_INSTR_BASE / 4] == 0x10000000);
			assert(regs[CP_RB_BASE / 4] == 0x10008000);
			assert(regs[CP_RB_RPTR_ADDR / 4] == 0x10010000);
			for (unsigned i = 0; i < 17; ++i) {
				uint64_t d = leaf(0x10000000 + i * 4096);
				assert((d & 0x0000fffffffff000ull) == 0x100000000ull + i * 4096);
				assert(!!(d & 128) == (i != 16));  /* RO SQE and ring */
				assert(((d >> 53) & 3) == (i >= 8 ? 3u : 0u));
			}
			assert(!leaf(0x10011000) && !leaf(0x4000) && !leaf(0x0ffff000));
		} else ++stops;
	}
	if (offset != CP_RB_WPTR) return;
	assert(starts == 1 && !stops && submits < 4);
	const unsigned ends[] = {9, 11, 15, 47}, op[] = {0x48, 0x66, 0x3d, 0x3d};
	unsigned start = regs[CP_RB_RPTR / 4];
	uint32_t *p = buffer + 0x8000 / 4 + start;
	assert(value == ends[submits] && (p[0] >> 28) == 7);
	assert(((p[0] >> 16) & 0x7f) == op[submits]);
	assert((p[0] & 0x7fff) == (submits == 3 ? 3 : value - start - 1));
	assert(parity(p[0] & 0xffff) && parity((p[0] >> 16) & 0xff));
	if (submits == 0) assert(p[1] == 0x2f && p[2] == 3 && p[3] == 0x20000000);
	if (submits == 1) assert(p[1] == 0);
	if (submits == 2) {
		assert(p[1] == 0x10010040 && p[2] == 0 && p[3] == 0x6180cafe);
		if (test != DROP_WRITE) buffer[0x10040 / 4] = p[3];
		if (test == STRAY_WRITE) guard[37] ^= 1;
	}
	if (submits == 3) {
		assert(ram && !writable && !user_root && start == 15);
		assert(buffer[0x10040/4] == 0x6180cafe);
		for (unsigned i = 0; i < 8; ++i, p += 4) {
			assert((p[0] >> 28) == 7 && (p[0] & 0x7fff) == 3);
			assert(((p[0] >> 16) & 127) == 0x3d);
			assert(parity(p[0] & 0xffff) && parity((p[0] >> 16) & 0xff));
			assert(p[1] == 0x10010200 + i*64 && !p[2] && p[3] == 0x618b0001 + i);
			if (test != SHORT_BATCH || i != 4) buffer[(0x10200 + i*64)/4] = p[3];
		}
		if (test == BATCH_FAULT) smmu[0x8058/4] |= 2;
	}
	++submits;
	if (test == STALL || (test == BATCH_STALL && submits == 4)) return;
	if (test == FAULT && submits == 2) smmu[0x8058 / 4] |= 0x40000002u;
	if (test == CP_ERROR && submits == 1) regs[CP_INTERRUPT_STATUS / 4] = 0x80;
	if (test == FINAL_FAULT && submits == 3) smmu[0x8058 / 4] |= 8;
	regs[CP_RB_RPTR / 4] = value;
}

static void
exercise(unsigned stage, int stop, unsigned commands)
{
	memset(regs, 0, sizeof(regs));
	memset(smmu, 0, sizeof(smmu));
	allocated = starts = stops = submits = 0;
	smmu[0x20 / 4] = 0x48016605;
	smmu[0x24 / 4] = 0x20008005;
	smmu[0x28 / 4] = 0x7511;
	/* Measured baseline CB_FSR on surya. TF + SS then reads 0x40000402. */
	smmu[0x8058 / 4] = 0x400;
	for (unsigned i = 0; i < 5; ++i) smmu[0xc00 / 4 + i] = 0x200ff;
	if (test == OCCUPIED) smmu[0x800 / 4] = 0x80000001u;
	if (test == BUSY) smmu[0x8000 / 4] = 1;
	struct surya_unixnu_smmu_report u = {3, 0, 0x8000, 0x48016605, 0x7511};
	struct surya_gpu_core_report r = {0};
	surya_gpu_core_run((uintptr_t)regs, stage, &u, &r);
	if (r.s2_stop != stop) fprintf(stderr, "expected stop %d, got %d code %d\n", stop, r.s2_stop, r.s2_code);
	assert(r.s2_stop == stop && submits == commands && starts == (commands || stop == 14) && stops == starts);
	if (!stop) assert(r.done == stage);
	else assert(r.done < stage);
	if (test == OCCUPIED) assert(smmu[0x800 / 4] == 0x80000001u);
	if (test == NORMAL) assert(r.fsr_start == 0x400 && r.cb_fsr == 0x400);
	if (test == FAULT) assert(r.cb_fsr == 0x40000402);
}

int
main(void)
{
	for (unsigned i = 0; i < sizeof(firmware) / 4; ++i) firmware[i] = i ^ 0xabcd0123u;
	test = NORMAL; exercise(2, 0, 2); exercise(3, 0, 3);
	test = STALL; exercise(3, 9, 1);
	test = FAULT; exercise(3, 10, 2);
	test = DROP_WRITE; exercise(3, 12, 3);
	test = STRAY_WRITE; exercise(3, 13, 3);
	test = OCCUPIED; exercise(3, 7, 0);
	test = BAD_BASE; exercise(3, 8, 0);
	test = BUSY; exercise(3, 6, 0);
	test = PRE_FAULT; exercise(3, 8, 0);
	test = CP_ERROR; exercise(3, 9, 1);
	test = FINAL_FAULT; exercise(3, 11, 3);
	ram = 1;
	test = NORMAL; exercise(2, 0, 2); exercise(3, 0, 4);
	writable = 1; exercise(3, 0, 3); writable = 0;
	user_root = 1; exercise(3, 0, 3); user_root = 0;
	test = START_IRQ; exercise(3, 14, 0);
	test = START_HW; exercise(3, 14, 0);
	test = START_CB; exercise(3, 14, 0);
	test = START_GLOBAL; exercise(3, 14, 0);
	test = OLD_RPTR; exercise(3, 14, 0);
	test = OLD_WPTR; exercise(3, 14, 0);
	test = DROP_WRITE; exercise(3, 12, 3);
	test = SHORT_BATCH; exercise(3, 16, 4);
	test = BATCH_FAULT; exercise(3, 15, 4);
	test = BATCH_STALL; exercise(3, 15, 4);
	puts("PASS");
	return 0;
}
