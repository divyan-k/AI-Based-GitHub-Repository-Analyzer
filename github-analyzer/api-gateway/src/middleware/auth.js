const jwt = require("jsonwebtoken");

module.exports = (req, res, next) => {
  const header = req.headers.authorization || "";
  if (!header.startsWith("Bearer ")) {
    return res.status(401).json({ error: "UNAUTHORIZED", message: "Missing Bearer token" });
  }

  const token = header.slice("Bearer ".length);
  const secret = process.env.JWT_SECRET || "change-this-in-production";

  try {
    req.user = jwt.verify(token, secret);
    return next();
  } catch (_err) {
    return res.status(401).json({ error: "UNAUTHORIZED", message: "Invalid token" });
  }
};
