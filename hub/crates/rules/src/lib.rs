//! The automation rules, as pure functions.
//!
//! Nothing here reads a clock, a database or the network: every input is an argument. That makes each rule one line in
//! a test table, and lets the same rules run under compressed time in the demo.
//!
//! Two small state machines and one decision:
//!
//! 1. Home state: `Away -> Arriving -> Home -> Away`. "Arriving" is the dwell: someone was sensed, but we wait to see
//!    whether they stay.
//! 2. Manual override, per device. `Suspended`: the user switched it off by hand, and automation leaves it alone until
//!    everyone has left. `Engaged`: the user switched it on by hand, and automation may adjust it by temperature
//!    straight away. In an empty home this lasts `Timing::unattended_s`, so a fan switched on remotely does not run for
//!    ever.
//! 3. [`desired_fan_level`]: from "what we know now" to "the level the fan should have, or leave it".
#![no_std]

/// At or above: fan at least level 2.
pub const HOT_TEMPERATURE_C: f64 = 29.0;
/// At or below: fan reduced to level 1. Between the two nothing changes (hysteresis).
pub const COOL_TEMPERATURE_C: f64 = 27.0;

/// Declares an enum together with the names it has in the database and on the wire, so the two cannot drift apart.
macro_rules! named {
    ($(#[$doc:meta])* $name:ident { $($variant:ident = $text:literal),+ $(,)? }) => {
        $(#[$doc])*
        #[derive(Clone, Copy, Debug, PartialEq, Eq)]
        pub enum $name { $($variant),+ }

        impl $name {
            pub const fn as_str(self) -> &'static str {
                match self { $(Self::$variant => $text),+ }
            }

            pub fn parse(text: &str) -> Option<Self> {
                match text { $($text => Some(Self::$variant),)+ _ => None }
            }
        }
    };
}

named!(HomeState { Away = "away", Arriving = "arriving", Home = "home" });
named!(Override { Suspended = "suspended", Engaged = "engaged" });
named!(
    /// Why a decision came out the way it did.
    Reason {
        Hot = "hot",
        CooledDown = "cooled_down",
        NobodyHome = "nobody_home",
        Idle = "idle",
        ComfortBand = "comfort_band",
        FanUnavailable = "fan_unavailable",
        CommandPending = "command_pending",
        ManualOffRespected = "manual_off_respected",
        Hold = "hold",
        WaitingForDwell = "waiting_for_dwell",
        StaleReading = "stale_reading",
    }
);

/// Durations in seconds.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Timing {
    /// Continuous presence before "arriving" becomes "home".
    pub dwell_s: f64,
    /// Quiet time after ANY command to the fan, manual or automatic.
    pub min_hold_s: f64,
    /// While arriving: this long without motion means "came in and left again".
    pub arrival_grace_s: f64,
    /// While home: this long without motion means "everyone left".
    pub away_after_s: f64,
    /// Switched on by hand in an empty home: this long without anyone and automation takes over.
    pub unattended_s: f64,
    /// A reading older than this is not acted on (never scaled).
    pub stale_after_s: f64,
}

impl Timing {
    pub const fn real(dwell_s: f64, min_hold_s: f64) -> Self {
        Self {
            dwell_s,
            min_hold_s,
            arrival_grace_s: 120.0,
            away_after_s: 600.0,
            unattended_s: 1800.0,
            stale_after_s: 60.0,
        }
    }

    /// The same rules in compressed time, for the demo.
    pub fn compressed(self, scale: f64) -> Self {
        Self {
            dwell_s: self.dwell_s / scale,
            min_hold_s: self.min_hold_s / scale,
            arrival_grace_s: self.arrival_grace_s / scale,
            away_after_s: self.away_after_s / scale,
            unattended_s: self.unattended_s / scale,
            stale_after_s: self.stale_after_s,
        }
    }
}

/// `since_presence_s` is 0 when someone is sensed right now, `None` if nobody was ever sensed.
pub fn next_home_state(timing: &Timing, state: HomeState, in_state_s: f64, since_presence_s: Option<f64>) -> HomeState {
    let silent = since_presence_s.unwrap_or(f64::INFINITY);
    match state {
        HomeState::Away if silent == 0.0 => HomeState::Arriving,
        HomeState::Arriving if silent > timing.arrival_grace_s => HomeState::Away,
        HomeState::Arriving if in_state_s >= timing.dwell_s => HomeState::Home,
        HomeState::Home if silent > timing.away_after_s => HomeState::Away,
        unchanged => unchanged,
    }
}

/// What the fan should do once the home is empty and the user has not asked for anything.
///
/// Decision: off. A fan cools people by moving air over skin; it does not lower the room's temperature, so in an empty
/// room even the lowest speed is spent for nothing. (An air conditioner would be different: there a setback temperature,
/// not "off", is the usual choice. Revisit this when an AC device kind exists.)
pub const FAN_LEVEL_WHEN_NOBODY_HOME: u8 = 0;

#[derive(Clone, Copy, Debug)]
pub struct FanContext {
    pub home: HomeState,
    pub manual: Option<Override>,
    /// Online and not in fault lockout.
    pub fan_available: bool,
    /// 0 when off.
    pub fan_level: u8,
    pub has_pending_command: bool,
    /// Above 0 while a recent command must be left to stand.
    pub hold_remaining_s: f64,
    /// `None` when no fresh reading exists.
    pub temperature_c: Option<f64>,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Decision {
    Set(u8, Reason),
    Leave(Reason),
}

/// The order matters: safety and the user first.
pub fn desired_fan_level(ctx: &FanContext) -> Decision {
    use Decision::{Leave, Set};
    let engaged = ctx.manual == Some(Override::Engaged);
    if !ctx.fan_available {
        return Leave(Reason::FanUnavailable); // offline or locked out: asking again cannot help
    }
    if ctx.has_pending_command {
        return Leave(Reason::CommandPending);
    }
    if ctx.manual == Some(Override::Suspended) {
        return Leave(Reason::ManualOffRespected);
    }
    if ctx.hold_remaining_s > 0.0 {
        return Leave(Reason::Hold); // also stops automation from undoing what the user just did
    }
    if ctx.home == HomeState::Away && !engaged {
        return if ctx.fan_level == FAN_LEVEL_WHEN_NOBODY_HOME {
            Leave(Reason::Idle)
        } else {
            Set(FAN_LEVEL_WHEN_NOBODY_HOME, Reason::NobodyHome)
        };
    }
    if ctx.home == HomeState::Arriving && !engaged {
        return Leave(Reason::WaitingForDwell);
    }
    match ctx.temperature_c {
        None => Leave(Reason::StaleReading),
        Some(t) if t >= HOT_TEMPERATURE_C && ctx.fan_level < 2 => Set(2, Reason::Hot),
        Some(t) if t <= COOL_TEMPERATURE_C && ctx.fan_level > 1 => Set(1, Reason::CooledDown),
        Some(t) if t > COOL_TEMPERATURE_C && t < HOT_TEMPERATURE_C => Leave(Reason::ComfortBand),
        Some(_) => Leave(Reason::Idle),
    }
}

/// What a confirmed manual command says about the user's wishes.
pub fn override_for(command: &str, level: Option<u8>) -> Override {
    if command == "off" || (command == "setLevel" && level == Some(0)) {
        Override::Suspended
    } else {
        Override::Engaged
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const T: Timing = Timing::real(300.0, 300.0);
    const HOT_AND_HOME: FanContext = FanContext {
        home: HomeState::Home,
        manual: None,
        fan_available: true,
        fan_level: 0,
        has_pending_command: false,
        hold_remaining_s: 0.0,
        temperature_c: Some(29.5),
    };

    #[test]
    fn the_fan_decision_table() {
        use Decision::{Leave, Set};
        let c = HOT_AND_HOME;
        let table = [
            (c, Set(2, Reason::Hot)),
            (FanContext { fan_level: 2, ..c }, Leave(Reason::Idle)),
            (FanContext { fan_level: 3, temperature_c: Some(27.0), ..c }, Set(1, Reason::CooledDown)),
            (FanContext { fan_level: 1, temperature_c: Some(20.0), ..c }, Leave(Reason::Idle)),
            (FanContext { temperature_c: Some(28.9), ..c }, Leave(Reason::ComfortBand)),
            (FanContext { home: HomeState::Arriving, ..c }, Leave(Reason::WaitingForDwell)),
            (FanContext { home: HomeState::Arriving, manual: Some(Override::Engaged), ..c }, Set(2, Reason::Hot)),
            (FanContext { home: HomeState::Away, ..c }, Leave(Reason::Idle)),
            (FanContext { home: HomeState::Away, fan_level: 2, ..c }, Set(0, Reason::NobodyHome)),
            (FanContext { manual: Some(Override::Suspended), ..c }, Leave(Reason::ManualOffRespected)),
            (FanContext { hold_remaining_s: 1.0, ..c }, Leave(Reason::Hold)),
            (FanContext { has_pending_command: true, ..c }, Leave(Reason::CommandPending)),
            (FanContext { fan_available: false, ..c }, Leave(Reason::FanUnavailable)),
            (FanContext { temperature_c: None, ..c }, Leave(Reason::StaleReading)),
        ];
        for (context, expected) in table {
            assert_eq!(desired_fan_level(&context), expected, "{context:?}");
        }
    }

    /// Every combination of inputs, not a sample: these are the promises a table of examples cannot prove.
    #[test]
    fn promises_that_hold_for_every_input() {
        let temperatures = [None, Some(f64::NAN), Some(-40.0), Some(27.0), Some(28.0), Some(29.0), Some(150.0)];
        for home in [HomeState::Away, HomeState::Arriving, HomeState::Home] {
            for manual in [None, Some(Override::Suspended), Some(Override::Engaged)] {
                for bits in 0..8u8 {
                    for fan_level in 0..=3 {
                        for temperature_c in temperatures {
                            let ctx = FanContext {
                                home,
                                manual,
                                fan_available: bits & 1 != 0,
                                has_pending_command: bits & 2 != 0,
                                hold_remaining_s: f64::from(bits & 4),
                                fan_level,
                                temperature_c,
                            };
                            let Decision::Set(level, reason) = desired_fan_level(&ctx) else { continue };
                            assert!(ctx.fan_available, "a locked-out fan was asked to move: {ctx:?}");
                            assert!(!ctx.has_pending_command && ctx.hold_remaining_s == 0.0, "{ctx:?}");
                            assert_ne!(manual, Some(Override::Suspended), "overruled the user's off: {ctx:?}");
                            assert_ne!(level, fan_level, "a command that changes nothing: {ctx:?}");
                            assert!(level <= 2);
                            assert!(level != 0 || reason == Reason::NobodyHome, "off for another reason: {ctx:?}");
                        }
                    }
                }
            }
        }
    }

    #[test]
    fn the_home_state_table() {
        use HomeState::{Arriving, Away, Home};
        for (state, in_state, since, expected) in [
            (Away, 0.0, None, Away),
            (Away, 0.0, Some(0.0), Arriving),
            (Away, 0.0, Some(30.0), Away), // old motion does not start an arrival
            (Arriving, T.dwell_s - 1.0, Some(0.0), Arriving),
            (Arriving, T.dwell_s, Some(0.0), Home),
            (Arriving, 10.0, Some(T.arrival_grace_s + 1.0), Away),
            (Home, 9999.0, Some(T.away_after_s), Home),
            (Home, 9999.0, Some(T.away_after_s + 1.0), Away),
        ] {
            assert_eq!(next_home_state(&T, state, in_state, since), expected);
        }
    }

    #[test]
    fn switching_to_level_zero_is_switching_off() {
        assert_eq!(override_for("off", None), Override::Suspended);
        assert_eq!(override_for("setLevel", Some(0)), Override::Suspended);
        assert_eq!(override_for("setLevel", Some(1)), Override::Engaged);
        assert_eq!(override_for("on", None), Override::Engaged);
    }

    #[test]
    fn the_age_limit_of_a_reading_is_not_compressed() {
        let fast = T.compressed(30.0);
        assert_eq!((fast.dwell_s, fast.stale_after_s), (10.0, 60.0));
    }
}
