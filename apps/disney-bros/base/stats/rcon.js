// Cliente RCON mínimo (Source RCON) para pedir um save-all ao servidor.
const net = require("net");

function packet(id, type, body) {
  const payload = Buffer.concat([
    Buffer.from(String(body), "utf8"),
    Buffer.from([0, 0]),
  ]);
  const length = 8 + payload.length;
  const buf = Buffer.alloc(4 + length);
  buf.writeInt32LE(length, 0);
  buf.writeInt32LE(id, 4);
  buf.writeInt32LE(type, 8);
  payload.copy(buf, 12);
  return buf;
}

function readPackets(socket, timeoutMs) {
  return new Promise((resolve, reject) => {
    const chunks = [];
    const timer = setTimeout(() => {
      cleanup();
      reject(new Error("Timeout RCON."));
    }, timeoutMs);

    const onData = (chunk) => chunks.push(chunk);
    const onError = (err) => {
      cleanup();
      reject(err);
    };
    const onEnd = () => {
      cleanup();
      resolve(Buffer.concat(chunks));
    };

    function cleanup() {
      clearTimeout(timer);
      socket.off("data", onData);
      socket.off("error", onError);
      socket.off("end", onEnd);
    }

    socket.on("data", onData);
    socket.on("error", onError);
    socket.on("end", onEnd);
  });
}

function parsePackets(buffer) {
  const packets = [];
  let offset = 0;
  while (offset + 4 <= buffer.length) {
    const length = buffer.readInt32LE(offset);
    if (offset + 4 + length > buffer.length) break;
    const id = buffer.readInt32LE(offset + 4);
    const type = buffer.readInt32LE(offset + 8);
    const body = buffer
      .subarray(offset + 12, offset + 4 + length - 2)
      .toString("utf8");
    packets.push({ id, type, body });
    offset += 4 + length;
  }
  return packets;
}

function command(host, port, password, body, timeoutMs = 8000) {
  return new Promise((resolve, reject) => {
    const socket = net.connect({ host, port });
    let settled = false;

    const finish = (err, value) => {
      if (settled) return;
      settled = true;
      socket.destroy();
      if (err) reject(err);
      else resolve(value);
    };

    socket.setTimeout(timeoutMs);
    socket.on("timeout", () => finish(new Error("Timeout RCON.")));
    socket.on("error", (err) => finish(err));

    socket.on("connect", () => {
      socket.write(packet(1, 3, password));
      let buffer = Buffer.alloc(0);
      let authed = false;

      socket.on("data", (chunk) => {
        buffer = Buffer.concat([buffer, chunk]);
        const packets = parsePackets(buffer);
        if (!authed) {
          const auth = packets.find((item) => item.type === 2);
          if (!auth) return;
          if (auth.id === -1) {
            finish(new Error("RCON recusou a password."));
            return;
          }
          authed = true;
          buffer = Buffer.alloc(0);
          socket.write(packet(2, 2, body));
          return;
        }
        const response = packets.find((item) => item.id === 2);
        if (response) finish(null, response.body);
      });
    });
  });
}

module.exports = { command };
