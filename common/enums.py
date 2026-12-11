from enum import StrEnum


class ActorRole(StrEnum):
    ANONYMOUS = "ANONYMOUS"
    BUSINESS_USER = "BUSINESS_USER"
    MEMBER = "MEMBER"
    LEADER = "LEADER"
    PLATFORM_ADMIN = "PLATFORM_ADMIN"
    SYSTEM = "SYSTEM"


class Scope(StrEnum):
    PLATFORM = "PLATFORM"
    LAB = "LAB"
