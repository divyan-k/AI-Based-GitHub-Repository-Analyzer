const ANALYSIS_ENGINE_URL = process.env.ANALYSIS_ENGINE_URL || "http://analysis-engine:8000";

async function analyzeRepo(payload) {
  const response = await fetch(`${ANALYSIS_ENGINE_URL}/analyze`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  const body = await response.json().catch(() => ({}));
  if (!response.ok) {
    const error = new Error(body.detail || body.message || "analysis-engine request failed");
    error.status = response.status;
    throw error;
  }
  return body;
}

module.exports = { analyzeRepo };
