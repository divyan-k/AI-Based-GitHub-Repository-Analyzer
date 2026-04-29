const express = require("express");
const { getPrisma } = require("../services/prisma");
const { streamJobEvents } = require("../sse/jobStream");

const router = express.Router();

router.get("/jobs/:id/status", async (req, res, next) => {
  try {
    const prisma = getPrisma();
    if (!prisma) {
      return res.status(503).json({ error: "DB_UNAVAILABLE", message: "Prisma client not ready" });
    }
    const job = await prisma.analysisJob.findUnique({
      where: { id: req.params.id },
      include: { results: true },
    });
    if (!job) {
      return res.status(404).json({ error: "NOT_FOUND", message: "Job not found" });
    }
    return res.json({
      id: job.id,
      status: job.status,
      progress_pct: job.progressPct || 0,
      result_ready: Array.isArray(job.results) && job.results.length > 0,
      error_detail: job.errorDetail || null,
    });
  } catch (err) {
    return next(err);
  }
});

router.get("/jobs/:id/stream", async (req, res) => {
  await streamJobEvents(req, res, req.params.id);
});

module.exports = router;
