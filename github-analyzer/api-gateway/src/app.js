const express = require("express");

const auth = require("./middleware/auth");
const rateLimit = require("./middleware/rateLimit");
const analyzeRouter = require("./routes/analyze");
const jobsRouter = require("./routes/jobs");
const questionsRouter = require("./routes/questions");

const app = express();
const port = Number(process.env.PORT || 3000);

app.use(express.json({ limit: "2mb" }));

app.get("/health", (_req, res) => {
  res.json({ status: "ok" });
});

app.use("/api/v1", auth, rateLimit);
app.use("/api/v1", analyzeRouter);
app.use("/api/v1", jobsRouter);
app.use("/api/v1", questionsRouter);

app.use((err, _req, res, _next) => {
  const status = err.status || err.statusCode || 500;
  const code = err.code || "INTERNAL_ERROR";
  res.status(status).json({
    error: code,
    message: err.message || "Unexpected error",
  });
});

const server = app.listen(port, () => {
  console.log(`api-gateway listening on ${port}`);
});

const gracefulShutdown = async () => {
  console.log("Shutting down api-gateway...");
  server.close(() => process.exit(0));
  setTimeout(() => process.exit(1), 5000).unref();
};

process.on("SIGINT", gracefulShutdown);
process.on("SIGTERM", gracefulShutdown);
