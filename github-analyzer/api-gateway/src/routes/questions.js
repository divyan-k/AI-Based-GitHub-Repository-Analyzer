const express = require("express");
const { getPrisma } = require("../services/prisma");

const router = express.Router();

router.get("/repos/:job_id/results", async (req, res, next) => {
  try {
    const prisma = getPrisma();
    if (!prisma) {
      return res.status(503).json({ error: "DB_UNAVAILABLE", message: "Prisma client not ready" });
    }
    const result = await prisma.result.findFirst({
      where: { jobId: req.params.job_id },
      include: { job: true, repository: true },
    });
    if (!result) {
      return res.status(404).json({ error: "NOT_FOUND", message: "Result not found" });
    }
    return res.json(result);
  } catch (err) {
    return next(err);
  }
});

router.patch("/jobs/:job_id/questions/:q_id", async (req, res, next) => {
  try {
    const prisma = getPrisma();
    if (!prisma) {
      return res.status(503).json({ error: "DB_UNAVAILABLE", message: "Prisma client not ready" });
    }

    const { is_approved, teacher_note } = req.body || {};
    const updated = await prisma.vivaQuestion.update({
      where: { id: req.params.q_id },
      data: {
        isApproved: typeof is_approved === "boolean" ? is_approved : null,
        teacherNote: typeof teacher_note === "string" ? teacher_note : null,
      },
    });
    return res.json(updated);
  } catch (err) {
    return next(err);
  }
});

module.exports = router;
