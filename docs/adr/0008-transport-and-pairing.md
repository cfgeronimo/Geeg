# ADR 0008: Transport and pairing

Status: accepted as the architect's default on 2026-12-18. For the owner's review at the plan gate.

## Context

The handoff (sections 5 and 7) sets the outline: a one-time pairing code, a short authentication
string that both sides confirm, trust on first use, an ECDSA P-256 identity in the Android
Keystore, TLS with a self-signed laptop certificate, no certificate authority, LAN first, an
optional mesh, and an optional relay behind a flag. This ADR fills in the parts it leaves open.

The design is sized for one owner on a home network. It is not a formally analysed protocol.

## Decision

### The listener

1. One listener on the laptop serves everything a device needs: HTTPS and WebSocket on one port.
   The default is 47611, and it can be changed in Settings. TLS 1.3 only.
2. The laptop's certificate is self-signed and made on first start. Its private key is wrapped by
   DPAPI. A device trusts the SHA-256 fingerprint it learned at pairing, and nothing else.
3. Devices connect to the laptop. The laptop never connects to a device.
4. The listener stays on the loopback address until the owner first opens pairing. Windows then
   asks once whether to allow it on the network; that prompt needs the owner.
5. If the port is taken, the app reports the clash. It does not pick another port silently.

### Finding the laptop

6. A device tries, in order: the address that worked last time; mDNS on the local network; a UDP
   broadcast probe, for networks that block mDNS; an address typed by hand; and the laptop's mesh
   address, if one is set.
7. Discovery only finds an address. Trust comes from the pinned fingerprint, so a false answer on
   the network cannot pass as the laptop.

### Pairing

8. The owner chooses "Pair a device" on the laptop. The laptop shows a one-time code: eight
   characters with no look-alike letters, valid for five minutes and for one use. Only one pairing
   can be open at a time.
9. The owner types the code into the phone. The code itself is never sent.
10. The phone connects and sends its public key and capability manifest. For this one exchange it
    accepts a certificate it does not know yet.
11. Both sides compute the same six-digit check string from the laptop certificate's fingerprint,
    the phone's public key and the code. Each shows it, and the owner confirms on both that they
    match. Someone in the middle would have to present a different certificate or key, cannot
    compute the string without the code, and so has a one in a million chance per attempt. Each
    attempt uses up the code.
12. After both confirmations the phone sends a keyed hash of the exchange, made with the code, and
    the laptop checks it. Then both sides pin: the phone stores the laptop's fingerprint, and the
    laptop stores the phone's public key, id, tier and manifest.

### Every later connection

13. The phone checks the laptop certificate against its pin. A mismatch ends the connection and is
    shown to the owner.
14. The laptop sends a random challenge. The phone signs the challenge, the laptop's fingerprint,
    its own device id and the protocol version with its P-256 key. The laptop checks the signature
    against the stored public key. Signing the fingerprint ties the answer to this laptop.
15. A device that is unknown or unpaired gets one answer, "not paired", and nothing more.

### Unpairing

16. "Unpair device" on the laptop deletes the device's public key and closes its connection. The
    event is audited. The device's leases run out and its tasks return to the queue.
17. Unpairing on the phone deletes its pin and tells the laptop when it can reach it. Pairing
    again starts with a new code.

### Artifacts

18. Artifacts go over the same listener, by SHA-256 and in byte ranges, so a broken transfer
    resumes where it stopped. The receiver hashes what arrived. On a mismatch the artifact is not
    stored, the sender is told, and the event is audited.

### Mesh and relay

19. Mesh: the same listener, reached over the laptop's Tailscale or WireGuard address. Geeg adds no
    mesh code. The owner lists the mesh address and devices try it. Off by default.
20. Relay: behind a flag. Phase 2 builds only the interface (a transport trait with one direct
    implementation). No relay is built unless the owner asks.
21. Nothing here needs a cloud service.

### Identity keys

22. N30 bridge: an ECDSA P-256 key made in the Android Keystore, not exportable, under its own
    alias, separate from the chat app's key.
23. Worker: the same scheme. Where a Termux worker keeps its private key is checked at Gate 4: in
    the Keystore through Termux's API add-on if that can make P-256 signatures, otherwise in a file
    only Termux can read. The manifest reports which, and the laptop shows it.

## Why not client certificates

Covey uses mutual TLS. Geeg gets the same result, both ends proving who they are, one layer up. A
Termux worker cannot hand a Keystore key to a TLS library, and a signed challenge works the same
way in the bridge and in the worker.

## Consequences

- The Android manifest keeps cleartext traffic switched off; the bridge uses TLS only.
- The bridge needs an HTTP client that trusts exactly one pinned certificate. That client belongs
  to the bridge alone. The chat app's provider clients keep the system trust store and are not
  touched.
