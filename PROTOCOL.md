# Socket v3

Windows opens one TCP connection to the configured Linux address and port. There is no HTTP, token exchange or source-address restriction. Client IDs are generated locally and identify ownership/reconnection, not credentials.

Handshake: `UPB3` magic, then a big-endian 32-bit length and UTF-8 JSON `{"client":"generated_id","version":3}`. Linux replies with length-prefixed `{"ok":true,"version":3}`. Handshake JSON is limited to 4096 bytes.

Frames use `!BII`: one-byte type, unsigned 32-bit channel, unsigned 32-bit payload size. Maximum payload 65536 bytes. Control uses channel zero. Linux allocates positive device channel IDs monotonically within the session.

| Type | Meaning |
|---|---|
| 1 SYNC | JSON desired state: revision and devices |
| 2 REPLY | JSON actual state/errors, matching revision |
| 3 OPEN | Linux requests one local usbipd stream, empty payload |
| 4 DATA | Raw USB/IP bytes for that stream |
| 5 CLOSE | Abort a stream |
| 6 CREDIT | Big-endian 32-bit receive-window credit |
| 7 FIN | Ordered half-close after all preceding bytes |

Each stream starts with 262144 bytes of credit in each direction. The receiver replenishes credit only after writing bytes to its local socket. Device streams have separate queues and workers; control is dispatched to a worker so a synchronous kernel import cannot block the reader delivering its own USB/IP reply. There are at most 32 streams per session.

OPEN has no destination parameter: the Windows bridge connects to the local usbipd service at `127.0.0.1:3240`. Linux assigns each persistent client a private `127.77.x.y:3240` endpoint. The Linux usbip tool connects there, and the program forwards the resulting stream over the existing outbound Windows connection. The bridge itself does not open a listener on Windows. The upstream usbipd service has its own listener.

The Linux desired-state coordinator retains the original persisted revision and ownership checks. Replacing a session closes the old channels; an old disconnect cannot cancel a replacement session's lease. Disconnect removes the current lease and closes kernel data paths. New sessions reconcile current rules rather than replaying old frames.

Configuration has only server listen address, port, usbip command path and state path. Internal client endpoint assignments are stored in the state journal. The endpoint map is not an IP allowlist.

## Reconciliation

Each desired device carries a rule ID, the client's current Bus ID and an incarnation ID. Windows retains the current request during a brief re-enumeration and refreshes the incarnation on a device replacement, Bus ID change or prolonged absence. Device notifications trigger a scan. Linux reports an owned attachment as pending for up to 15 seconds while the kernel enumerates it. An attachment is reported as attached once VHCI reaches status 006 and the USB device appears in sysfs. If enumeration times out, the service detaches the pending device and retries with backoff. A valid control error does not close the transport or existing USB streams.

## Deployment boundary

Socket v3 does not authenticate or encrypt connections. A client ID associates current requests with previous state and does not establish identity. Bind the service to an interface reachable only by trusted clients, such as an IPv4 address on a private VPN.
