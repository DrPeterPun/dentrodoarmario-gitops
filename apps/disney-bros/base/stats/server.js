// Sidecar: lê /data, pede save-all e serve o snapshot em /stats.
const fs = require("fs");
const http = require("http");
const path = require("path");
const { collect } = require("./stats-collect");
const { command } = require("./rcon");

const dataDir = process.env.DATA_DIR || "/data";
const port = Number(process.env.PORT || 8080);
const intervalMs = Number(process.env.INTERVAL_MS || 10 * 60 * 1000);

let snapshot = null;
let lastError = null;

function rconPassword() {
  const fromEnv = process.env.RCON_PASSWORD;
  if (fromEnv) return fromEnv;
  try {
    const props = fs.readFileSync(path.join(dataDir, "server.properties"), "utf8");
    const line = props.split("\n").find((row) => row.startsWith("rcon.password="));
    return line ? line.slice("rcon.password=".length).trim() : "";
  } catch {
    return "";
  }
}

async function refresh() {
  const password = rconPassword();
  if (password) {
    try {
      await command("127.0.0.1", 25575, password, "save-all flush", 20000);
    } catch (error) {
      lastError = error.message;
    }
  }
  snapshot = collect(dataDir);
  snapshot.source = "sidecar";
  lastError = null;
}

function send(res, status, body) {
  const payload = JSON.stringify(body);
  res.writeHead(status, {
    "Content-Type": "application/json",
    "Cache-Control": "no-store",
  });
  res.end(payload);
}

const server = http.createServer((req, res) => {
  if (req.url === "/health") {
    send(res, snapshot ? 200 : 503, { status: snapshot ? "ok" : "warming" });
    return;
  }
  if (req.url === "/stats") {
    if (!snapshot) {
      send(res, 503, { error: lastError || "Ainda sem snapshot." });
      return;
    }
    send(res, 200, snapshot);
    return;
  }
  send(res, 404, { error: "Rota não encontrada." });
});

refresh()
  .catch((error) => {
    lastError = error.message;
    console.error("Primeira recolha falhou:", error.message);
  })
  .finally(() => {
    server.listen(port, "0.0.0.0", () => {
      console.log(`Stats Minecraft em :${port}`);
    });
    setInterval(() => {
      refresh().catch((error) => {
        lastError = error.message;
        console.error("Recolha falhou:", error.message);
      });
    }, intervalMs);
  });
