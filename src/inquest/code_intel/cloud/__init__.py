"""Cloud deployment descriptors. Foundry manifests first, others on demand."""

from inquest.code_intel.cloud.cf import CfApplication, CfManifest, parse_cf_manifests

__all__ = ["CfApplication", "CfManifest", "parse_cf_manifests"]
