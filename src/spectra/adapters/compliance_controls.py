"""The controls and keywords of each compliance framework the report names.

Data only. ``compliance_mapping`` matches findings against it.
"""

from __future__ import annotations

from typing import TypedDict


class Soc2Criterion(TypedDict):
    """Shape of one SOC 2 trust-service-criterion entry."""

    label: str
    dimensions: tuple[str, ...]
    severities: tuple[str, ...]
    keywords: tuple[str, ...]


class CcSubControl(TypedDict):
    """Shape of one sub-control within a compliance category."""

    id: str
    desc: str
    keywords: tuple[str, ...]


class CcCategory(TypedDict):
    """Shape of one compliance category (SOC 2 CC / PCI DSS / NIST CSF)."""

    id: str
    category: str
    title: str
    dimensions: tuple[str, ...]
    controls: list[CcSubControl]


# ── OWASP Top 10 (2021 + 2024) ──────────────────────────────

OWASP_2021_CATEGORIES: dict[str, str] = {
    "A01": "A01:2021 Broken Access Control",
    "A02": "A02:2021 Cryptographic Failures",
    "A03": "A03:2021 Injection",
    "A04": "A04:2021 Insecure Design",
    "A05": "A05:2021 Security Misconfiguration",
    "A06": "A06:2021 Vulnerable and Outdated Components",
    "A07": "A07:2021 Identification and Auth Failures",
    "A08": "A08:2021 Software and Data Integrity Failures",
    "A09": "A09:2021 Security Logging and Monitoring Failures",
    "A10": "A10:2021 Server-Side Request Forgery",
}

OWASP_2025_CATEGORIES: dict[str, str] = {
    "A01": "A01:2025 Broken Access Control",
    "A02": "A02:2025 Security Misconfiguration",
    "A03": "A03:2025 Software Supply Chain Failures",
    "A04": "A04:2025 Cryptographic Failures",
    "A05": "A05:2025 Injection",
    "A06": "A06:2025 Insecure Design",
    "A07": "A07:2025 Authentication Failures",
    "A08": "A08:2025 Software or Data Integrity Failures",
    "A09": "A09:2025 Logging and Alerting Failures",
    "A10": "A10:2025 Mishandling of Exceptional Conditions",
}

# ── SOC 2 Trust Service Criteria ─────────────────────────────

SOC2_CRITERIA: dict[str, Soc2Criterion] = {
    "security": {
        "label": "Security (Common Criteria)",
        "dimensions": ("security", "architecture"),
        "severities": ("critical", "high", "medium"),
        "keywords": (
            "access control",
            "authentication",
            "authorization",
            "encryption",
            "firewall",
            "intrusion",
            "vulnerability",
        ),
    },
    "availability": {
        "label": "Availability",
        "dimensions": ("performance", "architecture"),
        "severities": ("critical", "high"),
        "keywords": (
            "uptime",
            "failover",
            "redundancy",
            "disaster recovery",
            "backup",
            "availability",
            "resilience",
            "timeout",
        ),
    },
    "processing_integrity": {
        "label": "Processing Integrity",
        "dimensions": ("quality", "architecture"),
        "severities": ("critical", "high", "medium"),
        "keywords": (
            "validation",
            "integrity",
            "accuracy",
            "completeness",
            "error handling",
            "data processing",
            "transaction",
        ),
    },
    "confidentiality": {
        "label": "Confidentiality",
        "dimensions": ("security",),
        "severities": ("critical", "high"),
        "keywords": (
            "encryption",
            "secret",
            "credential",
            "api key",
            "token",
            "password",
            "sensitive",
            "confidential",
            "pii",
        ),
    },
    "privacy": {
        "label": "Privacy",
        "dimensions": ("security", "documentation"),
        "severities": ("critical", "high", "medium"),
        "keywords": (
            "privacy",
            "gdpr",
            "personal data",
            "consent",
            "data retention",
            "anonymization",
            "pii",
            "ccpa",
        ),
    },
}

# ── SOC 2 Common Criteria Controls (CC1-CC9) ─────────────────

SOC2_CONTROLS: dict[str, CcCategory] = {
    "CC1": {
        "id": "CC1",
        "category": "Security",
        "title": "Control Environment",
        "dimensions": ("documentation", "architecture", "quality"),
        "controls": [
            {
                "id": "CC1.1",
                "desc": "Integrity and ethical values",
                "keywords": ("ethics", "code of conduct", "integrity"),
            },
            {
                "id": "CC1.2",
                "desc": "Board independence and oversight",
                "keywords": ("governance", "oversight", "board"),
            },
            {
                "id": "CC1.3",
                "desc": "Management structure and reporting",
                "keywords": ("roles", "responsibilities", "organizational"),
            },
            {
                "id": "CC1.4",
                "desc": "Commitment to competence",
                "keywords": ("training", "competency", "onboarding", "skills"),
            },
            {
                "id": "CC1.5",
                "desc": "Accountability for internal controls",
                "keywords": ("accountability", "ownership", "audit trail"),
            },
        ],
    },
    "CC2": {
        "id": "CC2",
        "category": "Security",
        "title": "Communication and Information",
        "dimensions": ("documentation", "quality", "architecture"),
        "controls": [
            {
                "id": "CC2.1",
                "desc": "Information for internal control",
                "keywords": (
                    "documentation",
                    "api doc",
                    "readme",
                    "specification",
                ),
            },
            {
                "id": "CC2.2",
                "desc": "Internal communication of objectives",
                "keywords": (
                    "logging",
                    "notification",
                    "alert",
                    "error reporting",
                ),
            },
            {
                "id": "CC2.3",
                "desc": "External communication",
                "keywords": ("external api", "webhook", "disclosure"),
            },
        ],
    },
    "CC3": {
        "id": "CC3",
        "category": "Security",
        "title": "Risk Assessment",
        "dimensions": ("security", "architecture", "quality"),
        "controls": [
            {
                "id": "CC3.1",
                "desc": "Specification of suitable objectives",
                "keywords": ("requirements", "specification", "validation"),
            },
            {
                "id": "CC3.2",
                "desc": "Risk identification and analysis",
                "keywords": ("risk", "threat model", "vulnerability assessment"),
            },
            {
                "id": "CC3.3",
                "desc": "Consideration of fraud risk",
                "keywords": ("injection", "tampering", "spoofing", "xss", "csrf"),
            },
            {
                "id": "CC3.4",
                "desc": "Identification of significant changes",
                "keywords": ("migration", "breaking change", "deprecation"),
            },
        ],
    },
    "CC4": {
        "id": "CC4",
        "category": "Security",
        "title": "Monitoring Activities",
        "dimensions": ("performance", "security", "quality"),
        "controls": [
            {
                "id": "CC4.1",
                "desc": "Ongoing and separate evaluations",
                "keywords": (
                    "monitoring",
                    "health check",
                    "metrics",
                    "observability",
                ),
            },
            {
                "id": "CC4.2",
                "desc": "Communication of deficiencies",
                "keywords": (
                    "alerting",
                    "incident",
                    "deficiency",
                    "remediation",
                ),
            },
        ],
    },
    "CC5": {
        "id": "CC5",
        "category": "Security",
        "title": "Control Activities",
        "dimensions": ("quality", "security", "architecture"),
        "controls": [
            {
                "id": "CC5.1",
                "desc": "Selection of control activities",
                "keywords": (
                    "input validation",
                    "sanitization",
                    "rate limit",
                    "error handling",
                ),
            },
            {
                "id": "CC5.2",
                "desc": "Technology general controls",
                "keywords": (
                    "automated test",
                    "ci/cd",
                    "static analysis",
                    "linting",
                ),
            },
            {
                "id": "CC5.3",
                "desc": "Deployment through policies",
                "keywords": (
                    "code standard",
                    "style guide",
                    "configuration",
                    "policy",
                ),
            },
        ],
    },
    "CC6": {
        "id": "CC6",
        "category": "Security",
        "title": "Logical and Physical Access Controls",
        "dimensions": ("security", "architecture"),
        "controls": [
            {
                "id": "CC6.1",
                "desc": "Logical access security software",
                "keywords": ("authentication", "authorization", "access control"),
            },
            {
                "id": "CC6.2",
                "desc": "Credential and secret management",
                "keywords": (
                    "credential",
                    "password",
                    "api key",
                    "secret",
                    "token",
                ),
            },
            {
                "id": "CC6.3",
                "desc": "Role-based access authorization",
                "keywords": (
                    "rbac",
                    "role-based",
                    "permission",
                    "least privilege",
                ),
            },
            {
                "id": "CC6.4",
                "desc": "Access removal and session management",
                "keywords": ("session", "logout", "expiration", "revocation"),
            },
            {
                "id": "CC6.5",
                "desc": "Physical access restrictions",
                "keywords": ("physical", "data center", "server room"),
            },
            {
                "id": "CC6.6",
                "desc": "System boundary protection",
                "keywords": ("firewall", "network", "cors", "csp", "boundary"),
            },
            {
                "id": "CC6.7",
                "desc": "Data transmission security",
                "keywords": ("encryption", "tls", "ssl", "https", "transit"),
            },
            {
                "id": "CC6.8",
                "desc": "Prevention of unauthorized software",
                "keywords": (
                    "dependency scan",
                    "code signing",
                    "integrity check",
                    "malware",
                ),
            },
        ],
    },
    "CC7": {
        "id": "CC7",
        "category": "Security",
        "title": "System Operations",
        "dimensions": ("performance", "architecture", "security"),
        "controls": [
            {
                "id": "CC7.1",
                "desc": "Infrastructure and availability monitoring",
                "keywords": ("uptime", "availability", "health", "monitoring"),
            },
            {
                "id": "CC7.2",
                "desc": "Security event detection",
                "keywords": ("intrusion", "anomaly", "suspicious", "detection"),
            },
            {
                "id": "CC7.3",
                "desc": "Security event evaluation",
                "keywords": ("triage", "severity", "classification"),
            },
            {
                "id": "CC7.4",
                "desc": "Incident response procedures",
                "keywords": (
                    "incident response",
                    "disaster recovery",
                    "backup",
                ),
            },
            {
                "id": "CC7.5",
                "desc": "Recovery and resilience",
                "keywords": (
                    "failover",
                    "redundancy",
                    "resilience",
                    "restoration",
                ),
            },
        ],
    },
    "CC8": {
        "id": "CC8",
        "category": "Security",
        "title": "Change Management",
        "dimensions": ("quality", "maintainability", "architecture"),
        "controls": [
            {
                "id": "CC8.1",
                "desc": "Change control processes",
                "keywords": (
                    "version control",
                    "code review",
                    "deployment",
                    "rollback",
                    "change management",
                ),
            },
        ],
    },
    "CC9": {
        "id": "CC9",
        "category": "Security",
        "title": "Risk Mitigation",
        "dimensions": ("maintainability", "security"),
        "controls": [
            {
                "id": "CC9.1",
                "desc": "Risk mitigation for business disruptions",
                "keywords": (
                    "resilience",
                    "failover",
                    "backup",
                    "disaster recovery",
                    "continuity",
                ),
            },
            {
                "id": "CC9.2",
                "desc": "Third-party and vendor risk management",
                "keywords": (
                    "third-party",
                    "dependency",
                    "supply chain",
                    "vendor",
                    "outdated",
                    "vulnerability",
                    "cve",
                ),
            },
        ],
    },
}

# ── PCI DSS 4.0 Requirement 6 Controls ──────────────────────

PCI_DSS_CONTROLS: dict[str, CcCategory] = {
    "R6.2": {
        "id": "R6.2",
        "category": "Secure Development",
        "title": "Secure Software Development",
        "dimensions": ("security", "quality"),
        "controls": [
            {
                "id": "6.2.1",
                "desc": "Secure development processes defined",
                "keywords": (
                    "code review",
                    "secure coding",
                    "development lifecycle",
                ),
            },
            {
                "id": "6.2.2",
                "desc": "Software development personnel trained",
                "keywords": (
                    "training",
                    "security awareness",
                    "developer education",
                ),
            },
            {
                "id": "6.2.3",
                "desc": "Code reviewed before release",
                "keywords": (
                    "code review",
                    "peer review",
                    "pull request",
                    "merge request",
                ),
            },
            {
                "id": "6.2.4",
                "desc": "Protection against common vulnerabilities",
                "keywords": (
                    "injection",
                    "xss",
                    "csrf",
                    "buffer overflow",
                    "owasp",
                ),
            },
        ],
    },
    "R6.3": {
        "id": "R6.3",
        "category": "Vulnerability Management",
        "title": "Security Vulnerabilities Identified and Addressed",
        "dimensions": ("security", "maintainability"),
        "controls": [
            {
                "id": "6.3.1",
                "desc": "Known vulnerabilities identified",
                "keywords": ("cve", "vulnerability", "advisory", "scan"),
            },
            {
                "id": "6.3.2",
                "desc": "Software inventory maintained",
                "keywords": (
                    "dependency",
                    "sbom",
                    "inventory",
                    "package",
                ),
            },
            {
                "id": "6.3.3",
                "desc": "Patches applied timely",
                "keywords": ("patch", "update", "upgrade", "outdated"),
            },
        ],
    },
    "R6.4": {
        "id": "R6.4",
        "category": "Application Security",
        "title": "Public-Facing Web Applications Protected",
        "dimensions": ("security", "architecture"),
        "controls": [
            {
                "id": "6.4.1",
                "desc": "Web application firewall or equivalent",
                "keywords": (
                    "waf",
                    "firewall",
                    "rate limit",
                    "csp",
                    "cors",
                ),
            },
            {
                "id": "6.4.2",
                "desc": "Automated attack detection",
                "keywords": (
                    "intrusion",
                    "detection",
                    "monitoring",
                    "anomaly",
                ),
            },
        ],
    },
    "R6.5": {
        "id": "R6.5",
        "category": "Change Management",
        "title": "Changes Managed Securely",
        "dimensions": ("quality", "maintainability"),
        "controls": [
            {
                "id": "6.5.1",
                "desc": "Change control procedures",
                "keywords": (
                    "version control",
                    "git",
                    "deployment",
                    "rollback",
                ),
            },
            {
                "id": "6.5.2",
                "desc": "Development/test/production separation",
                "keywords": (
                    "environment",
                    "staging",
                    "production",
                    "separation",
                ),
            },
        ],
    },
}

# ── NIST CSF 2.0 (6 Functions) ──────────────────────────────

NIST_CSF_CONTROLS: dict[str, CcCategory] = {
    "GV": {
        "id": "GV",
        "category": "Govern",
        "title": "Govern",
        "dimensions": ("documentation", "architecture", "quality"),
        "controls": [
            {
                "id": "GV.OC-01",
                "desc": "Organizational context understood",
                "keywords": (
                    "governance",
                    "policy",
                    "organizational",
                    "compliance",
                ),
            },
            {
                "id": "GV.RM-01",
                "desc": "Risk management objectives established",
                "keywords": (
                    "risk management",
                    "risk assessment",
                    "risk tolerance",
                ),
            },
        ],
    },
    "ID": {
        "id": "ID",
        "category": "Identify",
        "title": "Identify",
        "dimensions": ("security", "maintainability", "architecture"),
        "controls": [
            {
                "id": "ID.AM-01",
                "desc": "Asset inventory maintained",
                "keywords": (
                    "asset",
                    "inventory",
                    "dependency",
                    "sbom",
                    "package",
                ),
            },
            {
                "id": "ID.RA-01",
                "desc": "Risk assessment performed",
                "keywords": (
                    "vulnerability",
                    "threat",
                    "risk assessment",
                    "cve",
                    "scan",
                ),
            },
        ],
    },
    "PR": {
        "id": "PR",
        "category": "Protect",
        "title": "Protect",
        "dimensions": ("security", "architecture", "quality"),
        "controls": [
            {
                "id": "PR.AA-01",
                "desc": "Access control enforced",
                "keywords": (
                    "authentication",
                    "authorization",
                    "access control",
                    "rbac",
                ),
            },
            {
                "id": "PR.DS-01",
                "desc": "Data security ensured",
                "keywords": (
                    "encryption",
                    "tls",
                    "secret",
                    "credential",
                    "pii",
                ),
            },
            {
                "id": "PR.PS-01",
                "desc": "Platform security maintained",
                "keywords": (
                    "hardening",
                    "configuration",
                    "firewall",
                    "csp",
                    "cors",
                ),
            },
        ],
    },
    "DE": {
        "id": "DE",
        "category": "Detect",
        "title": "Detect",
        "dimensions": ("security", "performance", "quality"),
        "controls": [
            {
                "id": "DE.CM-01",
                "desc": "Continuous monitoring implemented",
                "keywords": (
                    "monitoring",
                    "logging",
                    "observability",
                    "metrics",
                    "health check",
                ),
            },
            {
                "id": "DE.AE-01",
                "desc": "Adverse event analysis performed",
                "keywords": (
                    "anomaly",
                    "detection",
                    "alerting",
                    "intrusion",
                    "suspicious",
                ),
            },
        ],
    },
    "RS": {
        "id": "RS",
        "category": "Respond",
        "title": "Respond",
        "dimensions": ("security", "quality", "documentation"),
        "controls": [
            {
                "id": "RS.AN-01",
                "desc": "Incident analysis conducted",
                "keywords": (
                    "incident",
                    "triage",
                    "root cause",
                    "post-mortem",
                ),
            },
            {
                "id": "RS.MI-01",
                "desc": "Incident mitigation applied",
                "keywords": (
                    "remediation",
                    "patch",
                    "rollback",
                    "mitigation",
                    "hotfix",
                ),
            },
        ],
    },
    "RC": {
        "id": "RC",
        "category": "Recover",
        "title": "Recover",
        "dimensions": ("architecture", "performance", "security"),
        "controls": [
            {
                "id": "RC.RP-01",
                "desc": "Recovery execution planned and tested",
                "keywords": (
                    "backup",
                    "disaster recovery",
                    "failover",
                    "resilience",
                    "restoration",
                ),
            },
        ],
    },
}


__all__ = [
    "NIST_CSF_CONTROLS",
    "OWASP_2021_CATEGORIES",
    "OWASP_2025_CATEGORIES",
    "PCI_DSS_CONTROLS",
    "SOC2_CONTROLS",
    "SOC2_CRITERIA",
    "CcCategory",
    "CcSubControl",
    "Soc2Criterion",
]
