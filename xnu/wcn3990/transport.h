/* Freestanding SM7150 radio protocol layer. All buffers belong to the caller.
 * The transport must serialize transactions and reset state on link loss.
 * See docs/SURYA-RADIO.md for wire format sources and unimplemented layers. */
#ifndef SURYA_WCN3990_TRANSPORT_H
#define SURYA_WCN3990_TRANSPORT_H
#include <stddef.h>
#include <stdint.h>

struct sr_hci_version {
	uint32_t product, soc;
	uint16_t rom, patch;
};

struct sr_hci_reader {
	uint8_t vendor[17];
	unsigned used;
};

size_t sr_hci_query(uint8_t *out, size_t capacity);
/* Returns 0 while awaiting a fragment, 1 for a matching version, -1 on
 * mismatch. Bytes after the event (including completion) stay with caller. */
int sr_hci_receive(struct sr_hci_reader *reader, const uint8_t *data,
    size_t count, size_t *consumed, struct sr_hci_version *out);
/* Frame a single fragment from an already verified firmware file. */
size_t sr_hci_fragment(const struct sr_hci_version *chip, const uint8_t *file,
    size_t size, size_t offset, uint8_t *out, size_t capacity);

enum sr_wifi_step {
	SR_REGISTER, SR_HOST_CAP, SR_MSA_INFO, SR_CHECK_REGIONS, SR_MSA_READY,
	SR_WAIT_MSA, SR_CAPABILITIES, SR_HAVE_BOARD, SR_FW_RUNNING
};
struct sr_msa_region {
	uint64_t address;
	uint32_t size;
	uint8_t secure;
};
struct sr_wifi {
	enum sr_wifi_step step;
	uint16_t pending;
	uint8_t count, msa_indication;
	struct sr_msa_region regions[2];
	uint32_t board;
};

/* QMI payloads for a connected WLFW (69, v1) QRTR endpoint only.
 * Zero-initialize before use. One outstanding request. No MMIO or DMA. */
size_t sr_wifi_request(struct sr_wifi *state, uint16_t txn, uint8_t *out, size_t capacity);
int sr_wifi_receive(struct sr_wifi *state, const uint8_t *packet, size_t size);
/* Only the future platform driver can confirm the requested memory setup. */
int sr_wifi_regions_configured(struct sr_wifi *state);
#endif
