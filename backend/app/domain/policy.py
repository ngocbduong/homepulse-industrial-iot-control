"""Who may do what. One table, read by `auth.require()`.

Roles are ordered: guest < member < owner. A permission names the *lowest* role that holds it.
The 3D security view and anyone who should only watch get `guest`.
"""
from __future__ import annotations

ROLE_RANK = {"guest": 0, "member": 1, "owner": 2}

PERMISSIONS: dict[str, str] = {
    "state.read": "guest",        # devices, telemetry, events, security posture, realtime stream
    "command.send": "member",     # on / off / setLevel
    "maintenance.run": "member",  # evaluate automations, offline scan
    "user.manage": "owner",       # create accounts
    "drill.run": "owner",         # active attack drill against the broker
    # Sending "off" to a device in FaultLockout CLEARS the fault and allows a restart.
    # Decision: owner only. A locked-out device is already de-energised, so nobody needs this permission to make
    # things safe; it is only needed to make the device usable again, and that should be the accountable person
    # after they have looked at why it tripped.
    "fault.reset": "owner",
}


def allows(role: str, permission: str) -> bool:
    return ROLE_RANK[role] >= ROLE_RANK[PERMISSIONS[permission]]


def permissions_of(role: str) -> list[str]:
    return sorted(name for name in PERMISSIONS if allows(role, name))
