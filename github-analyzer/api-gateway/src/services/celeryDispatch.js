const { analyzeRepo } = require("./engineClient");

async function dispatchAnalysis({ github_url, options }) {
  return analyzeRepo({ github_url, options: options || {} });
}

module.exports = { dispatchAnalysis };
