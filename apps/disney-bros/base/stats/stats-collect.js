// Agrega os JSON de stats e advancements do mundo Disney Bros.
const fs = require("fs");
const path = require("path");
const crypto = require("crypto");
const zlib = require("zlib");

const BOARD_LIMIT = 10;

const METRICS = [
  {
    id: "play_time",
    label: "Tempo jogado",
    field: "play_time_hours",
    format: "hours",
  },
  { id: "deaths", label: "Mortes", field: "deaths", format: "count" },
  {
    id: "distance_on_foot",
    label: "Distância a pé",
    field: "distance_on_foot_km",
    format: "km",
  },
  {
    id: "blocks_mined",
    label: "Blocos minerados",
    field: "blocks_mined",
    format: "count",
  },
  {
    id: "blocks_placed",
    label: "Blocos colocados",
    field: "blocks_placed",
    format: "count",
  },
  {
    id: "items_crafted",
    label: "Itens craftados",
    field: "items_crafted",
    format: "count",
  },
  { id: "mob_kills", label: "Mobs mortos", field: "mob_kills", format: "count" },
  { id: "jumps", label: "Saltos", field: "jumps", format: "count" },
  {
    id: "advancements",
    label: "Avanços",
    field: "advancements",
    format: "count",
  },
];

function readJson(file) {
  try {
    return JSON.parse(fs.readFileSync(file, "utf8"));
  } catch {
    return null;
  }
}

function offlineUuid(name) {
  const hash = crypto
    .createHash("md5")
    .update(`OfflinePlayer:${name}`, "utf8")
    .digest();
  const bytes = Buffer.from(hash);
  bytes[6] = (bytes[6] & 0x0f) | 0x30;
  bytes[8] = (bytes[8] & 0x3f) | 0x80;
  const hex = bytes.toString("hex");
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}

function addName(map, uuid, name) {
  if (!uuid || !name) return;
  if (!map.has(uuid)) map.set(uuid, name);
}

function namesFromJsonLists(dataDir) {
  const map = new Map();
  for (const file of ["usercache.json", "whitelist.json", "ops.json"]) {
    const rows = readJson(path.join(dataDir, file));
    if (!Array.isArray(rows)) continue;
    for (const row of rows) addName(map, row.uuid, row.name);
  }
  return map;
}

function namesFromText(text, map) {
  if (!text) return;
  const uuidPattern = /UUID of player (.+?) is ([0-9a-fA-F-]{36})/g;
  let match;
  while ((match = uuidPattern.exec(text))) {
    addName(map, match[2].toLowerCase(), match[1]);
  }
  const joinPattern = /: ([^\s]+) (?:joined|left) the game/g;
  while ((match = joinPattern.exec(text))) {
    addName(map, offlineUuid(match[1]), match[1]);
  }
}

function namesFromLogs(dataDir, map) {
  const logsDir = path.join(dataDir, "logs");
  if (!fs.existsSync(logsDir)) return;
  const files = fs.readdirSync(logsDir);
  for (const name of files) {
    const file = path.join(logsDir, name);
    try {
      if (name.endsWith(".log")) {
        namesFromText(fs.readFileSync(file, "utf8"), map);
      } else if (name.endsWith(".log.gz")) {
        namesFromText(zlib.gunzipSync(fs.readFileSync(file)).toString("utf8"), map);
      }
    } catch {
      // log ilegível: segue para o próximo
    }
  }
}

function fillOfflineNames(map) {
  const known = [...map.values()];
  for (const name of known) {
    addName(map, offlineUuid(name), name);
  }
}

function custom(stats, key) {
  return Number(stats?.["minecraft:custom"]?.[key] || 0);
}

function sumCategory(stats, category) {
  const values = stats?.[category];
  if (!values || typeof values !== "object") return 0;
  return Object.values(values).reduce((sum, value) => sum + Number(value || 0), 0);
}

function countAdvancements(file) {
  const data = readJson(file);
  if (!data || typeof data !== "object") return 0;
  return Object.entries(data).filter(
    ([key, value]) =>
      /^minecraft:(story|nether|end|adventure|husbandry)\//.test(key) &&
      value &&
      value.done === true,
  ).length;
}

function formatValue(format, value) {
  const number = Number(value) || 0;
  if (format === "hours") {
    return `${number.toLocaleString("pt-PT", { maximumFractionDigits: 1 })} h`;
  }
  if (format === "km") {
    return `${number.toLocaleString("pt-PT", { maximumFractionDigits: 1 })} km`;
  }
  return number.toLocaleString("pt-PT", { maximumFractionDigits: 0 });
}

function firstExisting(...candidates) {
  return candidates.find((dir) => dir && fs.existsSync(dir)) || null;
}

function collect(dataDir, extraNames = "") {
  const world = path.join(dataDir, "world");
  const statsDir = firstExisting(
    path.join(world, "players", "stats"),
    path.join(world, "stats"),
  );
  const advDir = firstExisting(
    path.join(world, "players", "advancements"),
    path.join(world, "advancements"),
  );

  const names = namesFromJsonLists(dataDir);
  namesFromLogs(dataDir, names);
  namesFromText(extraNames, names);
  fillOfflineNames(names);

  const statFiles = statsDir
    ? fs.readdirSync(statsDir).filter((name) => name.endsWith(".json"))
    : [];

  const minedIds = new Set();
  const rawStats = [];
  for (const file of statFiles) {
    const data = readJson(path.join(statsDir, file));
    const stats = data?.stats || {};
    for (const id of Object.keys(stats["minecraft:mined"] || {})) {
      minedIds.add(id);
    }
    rawStats.push({ uuid: file.replace(/\.json$/, "").toLowerCase(), stats });
  }

  const players = rawStats.map(({ uuid, stats }) => {
    const used = stats["minecraft:used"] || {};
    const placed = Object.entries(used).reduce((sum, [id, value]) => {
      return minedIds.has(id) ? sum + Number(value || 0) : sum;
    }, 0);
    const footCm =
      custom(stats, "minecraft:walk_one_cm") +
      custom(stats, "minecraft:sprint_one_cm") +
      custom(stats, "minecraft:crouch_one_cm");
    const advFile = advDir ? path.join(advDir, `${uuid}.json`) : null;
    return {
      uuid,
      name: names.get(uuid) || uuid.slice(0, 8),
      play_time_hours: custom(stats, "minecraft:play_time") / 72000,
      deaths: custom(stats, "minecraft:deaths"),
      distance_on_foot_km: footCm / 100000,
      blocks_mined: sumCategory(stats, "minecraft:mined"),
      blocks_placed: placed,
      items_crafted: sumCategory(stats, "minecraft:crafted"),
      mob_kills: custom(stats, "minecraft:mob_kills"),
      jumps: custom(stats, "minecraft:jump"),
      advancements: advFile && fs.existsSync(advFile) ? countAdvancements(advFile) : 0,
    };
  });

  const totals = {};
  for (const metric of METRICS) {
    totals[metric.field] = players.reduce(
      (sum, player) => sum + Number(player[metric.field] || 0),
      0,
    );
  }

  const boards = {};
  for (const metric of METRICS) {
    boards[metric.id] = players
      .filter((player) => Number(player[metric.field]) > 0)
      .sort((a, b) => {
        const delta = Number(b[metric.field]) - Number(a[metric.field]);
        return delta || a.name.localeCompare(b.name);
      })
      .slice(0, BOARD_LIMIT)
      .map((player, index) => ({
        rank: index + 1,
        uuid: player.uuid,
        name: player.name,
        value: player[metric.field],
        display: formatValue(metric.format, player[metric.field]),
      }));
  }

  return {
    generated_at: new Date().toISOString(),
    player_count: players.length,
    metrics: METRICS.map(({ id, label, field, format }) => ({
      id,
      label,
      field,
      format,
      total: totals[field],
      total_display: formatValue(format, totals[field]),
    })),
    totals,
    boards,
    players: players
      .map((player) => {
        const row = { uuid: player.uuid, name: player.name };
        for (const metric of METRICS) {
          row[metric.field] = player[metric.field];
          row[`${metric.field}_display`] = formatValue(
            metric.format,
            player[metric.field],
          );
        }
        return row;
      })
      .sort((a, b) => b.play_time_hours - a.play_time_hours || a.name.localeCompare(b.name)),
  };
}

module.exports = { collect, METRICS, formatValue };
