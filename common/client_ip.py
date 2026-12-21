"""Resolve the audit source IP for direct or trusted single-hop proxy requests."""

from ipaddress import ip_address


def canonical_ip(value):
    """Return a canonical IPv4/IPv6 address string, or None for invalid input."""
    if not isinstance(value, str) or not value or value != value.strip() or "," in value or "%" in value:
        return None
    try:
        parsed = ip_address(value)
    except ValueError:
        return None
    if parsed.version not in (4, 6):
        return None
    return str(ip_address(parsed.packed))


def resolve_client_ip(remote_addr, proxy_header, trusted_proxies):
    """Use the proxy header only when the direct peer is explicitly trusted."""
    peer = canonical_ip(remote_addr)
    if peer is None:
        return None
    trusted = {
        canonical for item in (trusted_proxies or ())
        if (canonical := canonical_ip(item)) is not None
    }
    if peer in trusted:
        client = canonical_ip(proxy_header)
        if client is not None:
            return client
    return peer