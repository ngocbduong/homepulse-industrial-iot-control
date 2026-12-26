//! Asks one rule one question from the command line. Used by the conformance tests.
use homepulse_rules::{Decision, FanContext, HomeState, Override, Timing, desired_fan_level, next_home_state};

fn main() {
    let words: Vec<String> = std::env::args().skip(1).collect();
    let words: Vec<&str> = words.iter().map(String::as_str).collect();
    let number = |text: &str| text.parse::<f64>().expect("a number");
    let optional = |text: &str| (text != "none").then(|| number(text));
    let home = |text: &str| HomeState::parse(text).expect("a home state");
    match words[..] {
        ["home", state, in_state, since] => {
            let timing = Timing::real(300.0, 300.0);
            println!("{}", next_home_state(&timing, home(state), number(in_state), optional(since)).as_str());
        }
        ["fan", state, manual, available, level, pending, hold, temperature] => {
            let context = FanContext {
                home: home(state),
                manual: Override::parse(manual),
                fan_available: available == "true",
                fan_level: level.parse().expect("a level"),
                has_pending_command: pending == "true",
                hold_remaining_s: number(hold),
                temperature_c: optional(temperature),
            };
            match desired_fan_level(&context) {
                Decision::Set(level, reason) => println!("{level} {}", reason.as_str()),
                Decision::Leave(reason) => println!("none {}", reason.as_str()),
            }
        }
        _ => panic!("usage: rules-table home|fan ..."),
    }
}
