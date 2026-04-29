let prisma = null;

function normalizeDatabaseUrl(url) {
  if (!url || typeof url !== "string") return url;
  return url
    .replace(/^postgresql\+asyncpg:\/\//, "postgresql://")
    .replace(/^postgres\+asyncpg:\/\//, "postgres://");
}

function getPrisma() {
  if (prisma) return prisma;
  try {
    // eslint-disable-next-line global-require
    const { PrismaClient } = require("@prisma/client");
    const dbUrl = normalizeDatabaseUrl(process.env.DATABASE_URL);
    prisma = dbUrl
      ? new PrismaClient({ datasources: { db: { url: dbUrl } } })
      : new PrismaClient();
    return prisma;
  } catch (_err) {
    return null;
  }
}

module.exports = { getPrisma };
