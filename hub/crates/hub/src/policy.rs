//! Who may do what: one table. A permission names the *lowest* role that holds it.
//! The 3D security view and anyone who should only watch get `Guest`.
use crate::model::Role;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Permission {
    StateRead,
    CommandSend,
    MaintenanceRun,
    UserManage,
    DrillRun,
    FaultReset,
}

pub const PERMISSIONS: [(&str, Permission, Role); 6] = [
    ("command.send", Permission::CommandSend, Role::Member), // on / off / setLevel
    ("drill.run", Permission::DrillRun, Role::Owner),        // active attack drill against the broker
    // Sending "off" to a device in fault lockout CLEARS the fault and allows a restart.
    // Decision: owner only. A locked-out device is already de-energised, so nobody needs this permission to make things
    // safe; it is only needed to make the device usable again, and that should be the accountable person after they have
    // looked at why it tripped.
    ("fault.reset", Permission::FaultReset, Role::Owner),
    ("maintenance.run", Permission::MaintenanceRun, Role::Member), // evaluate automations, offline scan
    ("state.read", Permission::StateRead, Role::Guest),            // devices, telemetry, events, realtime stream
    ("user.manage", Permission::UserManage, Role::Owner),          // create accounts
];

pub fn allows(role: Role, permission: Permission) -> bool {
    PERMISSIONS.iter().any(|(_, known, lowest)| *known == permission && role >= *lowest)
}

pub fn permissions_of(role: Role) -> Vec<&'static str> {
    PERMISSIONS.iter().filter(|(_, _, lowest)| role >= *lowest).map(|(name, ..)| *name).collect()
}
