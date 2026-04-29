"""Security scanner with layered tool execution and normalization."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from app.schemas.finding import Severity
from app.schemas.report import SecurityFinding


class SecurityScanner:
    async def scan(self, repo_path: str, dep_graph: dict) -> list[SecurityFinding]:
        layers = await asyncio.gather(
            self._scan_secrets(repo_path),
            self._scan_dependency_vulns(repo_path, dep_graph),
            self._scan_semgrep(repo_path),
            self._scan_llm_placeholder(),
        )

        findings: list[SecurityFinding] = []
        for layer in layers:
            findings.extend(layer)
        return findings

    async def _scan_secrets(self, repo_path: str) -> list[SecurityFinding]:
        payload = await self._run_json_cmd(
            ["detect-secrets", "scan", "--all-files", "--json"],
            cwd=repo_path,
        )
        findings: list[SecurityFinding] = []
        if not isinstance(payload, dict):
            return findings

        for file_path, items in payload.get("results", {}).items():
            for item in items or []:
                findings.append(
                    SecurityFinding(
                        tool="detect-secrets",
                        file=file_path,
                        line=max(int(item.get("line_number", 1)), 1),
                        rule_id=str(item.get("type", "SECRET")),
                        message=f"Potential secret detected: {item.get('type', 'unknown')}",
                        severity=Severity.CRITICAL,
                        weight=25,
                        cvss=None,
                    )
                )
        return findings

    async def _scan_dependency_vulns(self, repo_path: str, dep_graph: dict) -> list[SecurityFinding]:
        findings: list[SecurityFinding] = []

        if "python" in dep_graph:
            payload = await self._run_json_cmd(["pip-audit", "-f", "json"], cwd=repo_path)
            findings.extend(self._normalize_pip_audit(payload))

        if "node" in dep_graph:
            payload = await self._run_json_cmd(["npm", "audit", "--json"], cwd=repo_path)
            findings.extend(self._normalize_npm_audit(payload))

        return findings

    async def _scan_semgrep(self, repo_path: str) -> list[SecurityFinding]:
        cmd = [
            "semgrep",
            "--json",
            "--quiet",
            "--config",
            "p/owasp-top-ten",
            "--config",
            "p/xss",
            "--config",
            "p/sql-injection",
            "--config",
            "p/jwt",
            "--config",
            "p/secrets",
            repo_path,
        ]
        payload = await self._run_json_cmd(cmd, cwd=repo_path)
        findings: list[SecurityFinding] = []
        if not isinstance(payload, dict):
            return findings

        for result in payload.get("results", []):
            extra = result.get("extra", {})
            start = result.get("start", {})
            severity = self._map_semgrep_severity(extra.get("severity", "INFO"))
            findings.append(
                SecurityFinding(
                    tool="semgrep",
                    file=str(result.get("path", "")),
                    line=max(int(start.get("line", 1)), 1),
                    rule_id=str(result.get("check_id", "SEMGREP")),
                    message=str(extra.get("message", "")),
                    severity=severity,
                    weight=self._weight_for_severity(severity),
                    cvss=None,
                )
            )
        return findings

    async def _scan_llm_placeholder(self) -> list[SecurityFinding]:
        # Placeholder for Phase 8 LLM logic audit integration.
        return []

    async def _run_json_cmd(self, cmd: list[str], cwd: str) -> dict[str, Any] | list[Any] | None:
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=cwd,
            )
            stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=120)
        except (FileNotFoundError, asyncio.TimeoutError):
            return None

        out = stdout.decode("utf-8", errors="ignore").strip()
        if not out:
            return None
        try:
            return json.loads(out)
        except json.JSONDecodeError:
            return None

    def _normalize_pip_audit(self, payload: dict[str, Any] | list[Any] | None) -> list[SecurityFinding]:
        if not isinstance(payload, dict):
            return []
        findings: list[SecurityFinding] = []
        for dep in payload.get("dependencies", []):
            dep_name = dep.get("name", "dependency")
            for vuln in dep.get("vulns", []):
                cvss = self._extract_cvss(vuln)
                severity = self._severity_from_cvss(cvss)
                findings.append(
                    SecurityFinding(
                        tool="pip-audit",
                        file="requirements.txt",
                        line=1,
                        rule_id=str(vuln.get("id", "CVE-UNKNOWN")),
                        message=f"{dep_name}: {vuln.get('description', 'vulnerability found')}",
                        severity=severity,
                        weight=self._weight_for_severity(severity),
                        cvss=cvss,
                    )
                )
        return findings

    def _normalize_npm_audit(self, payload: dict[str, Any] | list[Any] | None) -> list[SecurityFinding]:
        if not isinstance(payload, dict):
            return []
        findings: list[SecurityFinding] = []
        vulnerabilities = payload.get("vulnerabilities", {})
        if not isinstance(vulnerabilities, dict):
            return findings

        for package_name, item in vulnerabilities.items():
            via_items = item.get("via", [])
            if not isinstance(via_items, list):
                continue
            for via in via_items:
                if not isinstance(via, dict):
                    continue
                cvss = self._extract_cvss(via)
                severity = self._severity_from_cvss(cvss)
                findings.append(
                    SecurityFinding(
                        tool="npm-audit",
                        file="package.json",
                        line=1,
                        rule_id=str(via.get("source") or via.get("name") or "NPM-AUDIT"),
                        message=f"{package_name}: {via.get('title', 'vulnerability found')}",
                        severity=severity,
                        weight=self._weight_for_severity(severity),
                        cvss=cvss,
                    )
                )
        return findings

    def _extract_cvss(self, vuln: dict[str, Any]) -> float | None:
        if "cvss" in vuln and isinstance(vuln["cvss"], (int, float)):
            return float(vuln["cvss"])
        cvss_obj = vuln.get("cvss")
        if isinstance(cvss_obj, dict):
            score = cvss_obj.get("score")
            if isinstance(score, (int, float)):
                return float(score)
        return None

    def _severity_from_cvss(self, cvss: float | None) -> Severity:
        if cvss is None:
            return Severity.MEDIUM
        if 9.0 <= cvss <= 10.0:
            return Severity.CRITICAL
        if 7.0 <= cvss < 9.0:
            return Severity.HIGH
        if 4.0 <= cvss < 7.0:
            return Severity.MEDIUM
        if 0.1 <= cvss < 4.0:
            return Severity.LOW
        return Severity.INFO

    def _map_semgrep_severity(self, value: str) -> Severity:
        val = str(value).upper()
        if val in {"ERROR", "CRITICAL"}:
            return Severity.CRITICAL
        if val in {"WARNING", "HIGH"}:
            return Severity.HIGH
        if val in {"MEDIUM"}:
            return Severity.MEDIUM
        if val in {"LOW"}:
            return Severity.LOW
        return Severity.INFO

    def _weight_for_severity(self, severity: Severity) -> int:
        if severity == Severity.CRITICAL:
            return 25
        if severity == Severity.HIGH:
            return 12
        if severity == Severity.MEDIUM:
            return 5
        if severity == Severity.LOW:
            return 2
        return 0
