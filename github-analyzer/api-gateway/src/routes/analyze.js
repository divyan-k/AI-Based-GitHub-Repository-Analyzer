const express = require("express");
const { dispatchAnalysis } = require("../services/celeryDispatch");

const router = express.Router();

router.post("/repos/analyze", async (req, res, next) => {
  try {
    const { github_url, options } = req.body || {};
    if (!github_url || typeof github_url !== "string") {
      return res.status(400).json({ error: "INVALID_URL", message: "github_url is required" });
    }

    const response = await dispatchAnalysis({ github_url, options });
    const isAsync = response.mode === "async";
    const status = isAsync ? 202 : 200;
    return res.status(status).json({
      job_id: response.job_id,
      mode: response.mode,
      status: response.status,
      stream_url: response.stream_url || (isAsync ? `/api/v1/jobs/${response.job_id}/stream` : null),
      result_url: response.result_url || `/api/v1/repos/${response.job_id}/results`,
      manifest: response.manifest,
    });
  } catch (err) {
    if (err.status === 400) {
      return res.status(400).json({ error: "INVALID_URL", message: err.message });
    }
    if (err.status === 404) {
      return res.status(404).json({ error: "REPO_NOT_FOUND", message: err.message });
    }
    if (err.status === 422) {
      return res.status(422).json({ error: "REPO_TOO_LARGE", message: err.message });
    }
    if (err.status === 429) {
      return res.status(429).json({ error: "RATE_LIMITED", message: err.message });
    }
    return next(err);
  }
});

module.exports = router;
