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

/* Read the controller identity after reset. The caller retains the verified
 * immutable crnv21.bin until this exchange completes. Never log H4 bytes.
 * A distinct value is only a candidate, not proof of a provisioned address. */
enum sr_addr_result {
	SR_ADDR_ERROR = -1, SR_ADDR_PENDING, SR_ADDR_ZERO, SR_ADDR_ERASED,
	SR_ADDR_NVM_DEFAULT, SR_ADDR_DISTINCT
};
struct sr_addr_check {
	const uint8_t *reference;
	uint8_t used, nonzero, not_ff, differs;
};
size_t sr_hci_read_addr(struct sr_addr_check *check, const struct sr_hci_version *chip,
    const uint8_t *nvm, size_t size, uint8_t *out, size_t capacity);
enum sr_addr_result sr_hci_addr_event(struct sr_addr_check *check,
    const uint8_t *data, size_t count, size_t *consumed);

/* Frame a single fragment from an already verified firmware file. */
size_t sr_hci_fragment(const struct sr_hci_version *chip, const uint8_t *file,
    size_t size, size_t offset, uint8_t *out, size_t capacity);

enum sr_hci_stage {
	SR_HCI_IDLE, SR_HCI_READY, SR_HCI_WRITING, SR_HCI_VENDOR, SR_HCI_COMPLETE,
	SR_HCI_DONE, SR_HCI_FAILED
};
struct sr_hci_transfer {
	enum sr_hci_stage stage;
	struct sr_hci_version chip;
	const uint8_t *file;
	size_t size, offset, queued;
	uint8_t mode, used;
};
/* Transfer exactly one pre-verified, immutable local TLV. The platform owns
 * the UART, flow control, timeouts, firmware selection and controller reset.
 * The transport must call sent() once the entire H4 frame has drained. */
int sr_hci_start(struct sr_hci_transfer *x, const struct sr_hci_version *chip,
    const uint8_t *file, size_t size);
size_t sr_hci_next(struct sr_hci_transfer *x, uint8_t *out, size_t capacity);
int sr_hci_sent(struct sr_hci_transfer *x, size_t bytes);
int sr_hci_ack(struct sr_hci_transfer *x, const uint8_t *data, size_t size, size_t *used);
void sr_hci_abort(struct sr_hci_transfer *x);

enum sr_wifi_step {
	SR_REGISTER, SR_HOST_CAP, SR_MSA_INFO, SR_CHECK_REGIONS, SR_MSA_READY,
	SR_WAIT_MSA, SR_CAPABILITIES, SR_HAVE_BOARD, SR_FW_RUNNING,
	SR_SEND_BDF, SR_CAL_REPORT, SR_WAIT_FW,
	SR_WLAN_CONFIG, SR_WLAN_MODE, SR_WAIT_HTC
};
#define SR_BDF_SIZE 26328u
#define SR_BDF_CHUNK 6144u
#define SR_BDF_PACKET (SR_BDF_CHUNK + 41u)
#define SR_WLAN_CONFIG_PACKET 559u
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
	uint32_t chip, family, board;
	uint8_t chip_present, board_present;
	const uint8_t *bdf;
	uint32_t bdf_sent;
	uint8_t fw_indication;
};

/* QMI payloads for a connected WLFW (69, v1) QRTR endpoint only.
 * Zero-initialize before use. One outstanding request. No MMIO or DMA. */
size_t sr_wifi_request(struct sr_wifi *state, uint16_t txn, uint8_t *out, size_t capacity);
int sr_wifi_receive(struct sr_wifi *state, const uint8_t *packet, size_t size);
/* Only the future platform driver can confirm the requested memory setup. */
int sr_wifi_regions_configured(struct sr_wifi *state);
/* Only the verified Xiaomi Surya SNOC tuple has a board file here. The
 * platform must hash this exact immutable buffer before supplying it.
 * Keep the buffer alive until CAL_REPORT or reset. */
const char *sr_wifi_board_name(const struct sr_wifi *state);
int sr_wifi_board(struct sr_wifi *state, const uint8_t *bdf, size_t size,
    const uint8_t sha256[32]);
/* Explicitly start the SNOC configuration exchange after this session
 * loaded J20G and got FW_READY. No copy engine or radio I/O here. */
int sr_wifi_configure(struct sr_wifi *state);
void sr_wifi_reset(struct sr_wifi *state);

/* A single direct AP/modem QRTR v1 route over a caller-owned GLINK
 * channel. Only the WLFW service is bound. The channel retains ownership
 * of HELLO, remote flow control, retries and modem restart notifications. */
struct sr_qrtr {
	uint32_t local, port, peer, server, instance;
	struct sr_wifi wifi;
};
enum sr_qrtr_result {
	SR_QRTR_INVALID = -1, SR_QRTR_IGNORE, SR_QRTR_FOUND, SR_QRTR_REPLY, SR_QRTR_LOST
};
int sr_qrtr_init(struct sr_qrtr *q, uint32_t local, uint32_t port, uint32_t peer);
void sr_qrtr_disconnect(struct sr_qrtr *q);
int sr_qrtr_receive(struct sr_qrtr *q, const uint8_t *frame, size_t size);
size_t sr_qrtr_request(struct sr_qrtr *q, uint16_t txn, uint8_t *frame, size_t capacity);
#endif
