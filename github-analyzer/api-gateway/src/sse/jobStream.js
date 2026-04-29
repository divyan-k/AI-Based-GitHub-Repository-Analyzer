const Redis = require("ioredis");

async function streamJobEvents(req, res, jobId) {
  const redisUrl = process.env.REDIS_URL || "redis://redis:6379/0";
  const sub = new Redis(redisUrl);
  const channel = `job:${jobId}:events`;

  res.setHeader("Content-Type", "text/event-stream");
  res.setHeader("Cache-Control", "no-cache");
  res.setHeader("Connection", "keep-alive");
  res.flushHeaders?.();

  const heartbeat = setInterval(() => {
    res.write(`event: heartbeat\ndata: {"ts":${Date.now()}}\n\n`);
  }, 15000);

  const onMessage = (_channel, message) => {
    let payload = null;
    try {
      payload = JSON.parse(message);
    } catch (_err) {
      payload = { type: "status", message };
    }
    const type = payload.type || "status";
    res.write(`event: ${type}\ndata: ${JSON.stringify(payload)}\n\n`);
    if (type === "complete" || type === "error") {
      cleanup();
    }
  };

  const cleanup = async () => {
    clearInterval(heartbeat);
    sub.off("message", onMessage);
    await sub.unsubscribe(channel).catch(() => {});
    await sub.quit().catch(() => {});
    if (!res.writableEnded) res.end();
  };

  sub.on("message", onMessage);
  await sub.subscribe(channel);
  req.on("close", cleanup);
}

module.exports = { streamJobEvents };
