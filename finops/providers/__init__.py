"""Cloud providers. AWS stays the default so existing scan() and apply_plan() keep working."""

from .aws import AwsProvider
from .azure import AzureProvider
from .base import MissingSDK, Provider
from .gcp import GcpProvider

PROVIDERS = {
    "aws": AwsProvider,
    "azure": AzureProvider,
    "gcp": GcpProvider,
}


def get_provider(name: str, **kwargs) -> Provider:
    try:
        cls = PROVIDERS[name]
    except KeyError as e:
        raise ValueError(f"unknown cloud {name!r}; expected one of {sorted(PROVIDERS)}") from e
    return cls(**kwargs)


__all__ = ["PROVIDERS", "AwsProvider", "AzureProvider", "GcpProvider", "MissingSDK", "Provider", "get_provider"]
