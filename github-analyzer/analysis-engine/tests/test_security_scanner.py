from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, patch

from app.modules.security_scanner import SecurityScanner
from app.schemas.finding import Severity


class SecurityScannerTests(unittest.IsolatedAsyncioTestCase):
    async def test_scan_normalizes_security_findings(self) -> None:
        scanner = SecurityScanner()

        async def fake_run_json_cmd(cmd: list[str], cwd: str):
            if cmd[:2] == ["detect-secrets", "scan"]:
                return {
                    "results": {
                        "src/app.py": [{"line_number": 10, "type": "AWS Access Key"}],
                    }
                }
            if cmd[0] == "pip-audit":
                return {
                    "dependencies": [
                        {
                            "name": "requests",
                            "vulns": [{"id": "CVE-1", "description": "desc", "cvss": 9.8}],
                        }
                    ]
                }
            if cmd[0] == "npm":
                return {
                    "vulnerabilities": {
                        "lodash": {
                            "via": [{"source": "GHSA-1", "title": "Prototype pollution", "cvss": {"score": 7.5}}]
                        }
                    }
                }
            if cmd[0] == "semgrep":
                return {
                    "results": [
                        {
                            "path": "src/app.py",
                            "check_id": "python.lang.security.audit",
                            "start": {"line": 5},
                            "extra": {"message": "unsafe call", "severity": "WARNING"},
                        }
                    ]
                }
            return None

        with patch.object(SecurityScanner, "_run_json_cmd", new=AsyncMock(side_effect=fake_run_json_cmd)):
            findings = await scanner.scan(repo_path=".", dep_graph={"python": ["requests"], "node": {"dependencies": {}}})

        self.assertGreaterEqual(len(findings), 4)
        self.assertTrue(any(f.tool == "detect-secrets" and f.severity == Severity.CRITICAL for f in findings))
        self.assertTrue(any(f.tool == "pip-audit" and f.cvss == 9.8 and f.severity == Severity.CRITICAL for f in findings))
        self.assertTrue(any(f.tool == "npm-audit" and f.severity == Severity.HIGH for f in findings))
        self.assertTrue(any(f.tool == "semgrep" and f.severity == Severity.HIGH for f in findings))


if __name__ == "__main__":
    unittest.main()
