// A stand-in for the N30's bridge, for the end-to-end run: a P-256 identity, and a WebSocket
// over TLS that trusts exactly one certificate. It speaks docs/PROTOCOL.md as the bridge will.
//
// The WebSocket is written out by hand over node:tls, because the pin must be checked on the
// very connection the messages travel on, and Node's own WebSocket does not show its
// certificate.
import crypto from "node:crypto";
import tls from "node:tls";

const sha256 = (...parts) => {
  const hash = crypto.createHash("sha256");
  for (const part of parts) hash.update(part);
  return hash.digest();
};

/** A phone's identity: a P-256 key made for this run, and the id that follows from it. */
export function makePhone(name) {
  const { publicKey, privateKey } = crypto.generateKeyPairSync("ec", { namedCurve: "prime256v1" });
  const spki = publicKey.export({ type: "spki", format: "der" });
  const id = sha256(spki).subarray(0, 16).toString("hex");
  const manifest = {
    device_id: id,
    display_name: name,
    model: "stand-in",
    android_version: "14",
    sdk_int: 34,
    program: "bridge",
    app_version: "0.1.0",
    key_storage: "file",
    capabilities: { shell: false, display: { present: true }, network: ["wifi"] },
    limits: { concurrent_tasks: 0, max_artifact_bytes: 1000000 },
  };
  return {
    id,
    name,
    spki,
    manifest,
    /** The six digits the phone shows for the owner to compare. */
    checkString(fingerprint, code) {
      const digest = sha256("geeg-pair-v1", Buffer.from([0]), fingerprint, spki, code);
      return String(digest.readUInt32BE(0) % 1000000).padStart(6, "0");
    },
    /** What the phone sends once the owner has confirmed on both screens. */
    keyedHash(fingerprint, code, pairingId) {
      const key = sha256("geeg-pair-key-v1", Buffer.from([0]), code);
      const mac = crypto.createHmac("sha256", key);
      for (const part of ["geeg-pair-confirm-v1", Buffer.from([0]), fingerprint, spki, pairingId]) mac.update(part);
      return mac.digest("hex");
    },
    /** The proof for a challenge: a signature over the label, nonce, fingerprint, id and version. */
    proof(fingerprint, nonceBase64, version) {
      const versionBytes = Buffer.alloc(4);
      versionBytes.writeUInt32BE(version);
      const message = Buffer.concat([Buffer.from("geeg-proof-v1"), Buffer.from([0]), Buffer.from(nonceBase64, "base64"), fingerprint, Buffer.from(id, "ascii"), versionBytes]);
      return crypto.sign("sha256", message, { key: privateKey, dsaEncoding: "der" }).toString("base64");
    },
  };
}

/**
 * Opens a WebSocket to the laptop. With a pin, the connection ends unless the laptop's
 * certificate has exactly that fingerprint. Without one, as in pairing, the fingerprint is
 * read and returned for the phone to keep.
 */
export async function openWire(port, pin) {
  const socket = tls.connect({ host: "127.0.0.1", port, rejectUnauthorized: false, minVersion: "TLSv1.3", ALPNProtocols: ["http/1.1"] });
  await new Promise((resolve, reject) => {
    socket.once("secureConnect", resolve);
    socket.once("error", reject);
  });
  const fingerprint = sha256(socket.getPeerCertificate(true).raw);
  if (pin && !fingerprint.equals(pin)) {
    socket.destroy();
    throw new Error("the laptop's certificate does not match the pin");
  }

  let buffered = Buffer.alloc(0);
  let upgraded = false;
  let closed = false;
  const frames = [];
  const waiters = [];
  const wake = () => {
    while (waiters.length > 0 && (frames.length > 0 || closed)) waiters.shift()(frames.length > 0 ? frames.shift() : null);
  };
  const sendFrame = (opcode, payload) => {
    const mask = crypto.randomBytes(4);
    const head = payload.length < 126 ? Buffer.from([0x80 | opcode, 0x80 | payload.length]) : Buffer.from([0x80 | opcode, 0x80 | 126, payload.length >> 8, payload.length & 0xff]);
    const masked = Buffer.from(payload);
    for (let i = 0; i < masked.length; i++) masked[i] ^= mask[i % 4];
    socket.write(Buffer.concat([head, mask, masked]));
  };
  let upgradeDone;
  const upgradedPromise = new Promise((resolve, reject) => {
    upgradeDone = { resolve, reject };
  });
  socket.on("data", (chunk) => {
    buffered = Buffer.concat([buffered, chunk]);
    if (!upgraded) {
      const end = buffered.indexOf("\r\n\r\n");
      if (end < 0) return;
      const head = buffered.subarray(0, end).toString("latin1");
      buffered = buffered.subarray(end + 4);
      if (!head.startsWith("HTTP/1.1 101")) {
        upgradeDone.reject(new Error(`the laptop refused the WebSocket: ${head.split("\r\n")[0]}`));
        return;
      }
      upgraded = true;
      upgradeDone.resolve();
    }
    // Frames from a server are not masked. Messages here are whole frames of text.
    while (buffered.length >= 2) {
      const opcode = buffered[0] & 0x0f;
      let length = buffered[1] & 0x7f;
      let at = 2;
      if (length === 126) {
        if (buffered.length < 4) return;
        length = buffered.readUInt16BE(2);
        at = 4;
      } else if (length === 127) {
        if (buffered.length < 10) return;
        length = Number(buffered.readBigUInt64BE(2));
        at = 10;
      }
      if (buffered.length < at + length) return;
      const payload = buffered.subarray(at, at + length);
      buffered = buffered.subarray(at + length);
      if (opcode === 1) frames.push(JSON.parse(payload.toString("utf8")));
      else if (opcode === 9) sendFrame(10, payload);
      else if (opcode === 8) {
        closed = true;
        socket.end();
      }
      wake();
    }
  });
  const end = () => {
    closed = true;
    wake();
  };
  socket.on("close", end);
  socket.on("error", end);

  socket.write(
    `GET /v1/session HTTP/1.1\r\nHost: 127.0.0.1:${port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: ${crypto.randomBytes(16).toString("base64")}\r\nSec-WebSocket-Version: 13\r\n\r\n`,
  );
  await upgradedPromise;

  /** The next message, or null when the laptop closed the connection. */
  const next = (seconds = 20) =>
    new Promise((resolve, reject) => {
      const waiter = (frame) => {
        clearTimeout(timer);
        resolve(frame);
      };
      const timer = setTimeout(() => {
        // A wait that gave up must not take the message that comes later.
        const at = waiters.indexOf(waiter);
        if (at >= 0) waiters.splice(at, 1);
        reject(new Error(`the laptop said nothing for ${seconds} s`));
      }, seconds * 1000);
      waiters.push(waiter);
      wake();
    });
  const send = (type, body, re) => {
    const msgId = crypto.randomUUID();
    sendFrame(1, Buffer.from(JSON.stringify({ v: 1, type, msg_id: msgId, ...(re ? { re } : {}), body })));
    return msgId;
  };
  return {
    fingerprint,
    send,
    next,
    /** The next message of this type. Messages of other types on the way are returned too. */
    async until(type, seconds = 20) {
      const others = [];
      for (;;) {
        const frame = await next(seconds);
        if (!frame) throw new Error(`the connection closed before ${type}; got ${others.map((f) => f.type).join(", ")}`);
        if (frame.type === type) return { frame, others };
        others.push(frame);
      }
    },
    ack: (frame) => send("ack", {}, frame.msg_id),
    close: () => socket.destroy(),
    get closed() {
      return closed;
    },
  };
}

/** Opens a session: hello, challenge, proof, welcome. */
export async function signIn(phone, port, pin) {
  const wire = await openWire(port, pin);
  wire.send("hello", { device_id: phone.id, versions: [1], program: "bridge", program_version: "0.1.0" });
  const first = await wire.next();
  if (!first || first.type !== "challenge") {
    return { wire, refused: first };
  }
  wire.send("proof", { signature: phone.proof(pin, first.body.nonce, first.body.version), manifest: phone.manifest });
  const { frame: welcome } = await wire.until("welcome");
  return { wire, welcome };
}
