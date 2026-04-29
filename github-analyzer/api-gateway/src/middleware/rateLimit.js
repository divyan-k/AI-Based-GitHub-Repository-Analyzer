const Redis = require("ioredis");

const LIMIT = 10;
const WINDOW_SECONDS = 60;
let redis = null;
const localCounts = new Map();

function getUserId(req) {
  const userId = req.user && (req.user.sub || req.user.id || req.user.user_id);
  return String(userId || "anonymous");
}

function minuteBucket() {
  return Math.floor(Date.now() / (WINDOW_SECONDS * 1000));
}

function getRedis() {
  if (redis) return redis;
  const url = process.env.REDIS_URL;
  if (!url) return null;
  redis = new Redis(url, { lazyConnect: true, maxRetriesPerRequest: 1 });
  redis.connect().catch(() => {});
  return redis;
}

module.exports = async (req, res, next) => {
  const bucket = minuteBucket();
  const userId = getUserId(req);
  const key = `ratelimit:${userId}:${bucket}`;

  const redisClient = getRedis();
  if (redisClient && redisClient.status === "ready") {
    try {
      const count = await redisClient.incr(key);
      if (count === 1) await redisClient.expire(key, WINDOW_SECONDS);
      if (count > LIMIT) {
        return res.status(429).json({ error: "RATE_LIMITED", message: "Rate limit exceeded" });
      }
      return next();
    } catch (_err) {
      // fallback to local map
    }
  }

  const current = localCounts.get(key) || 0;
  const nextCount = current + 1;
  localCounts.set(key, nextCount);
  if (nextCount > LIMIT) {
    return res.status(429).json({ error: "RATE_LIMITED", message: "Rate limit exceeded" });
  }
  return next();
};
