#!/usr/bin/env tclsh
# Development utility: validates that a JSON telemetry fixture carries core keys.
# It intentionally avoids non-standard Tcl packages so it can run in a stock Tcl shell.

if {$argc != 1} {
    puts stderr "Usage: tclsh telemetry_fixture_check.tcl <fixture.json>"
    exit 2
}

set filePath [lindex $argv 0]
set handle [open $filePath r]
set content [read $handle]
close $handle

set requiredKeys {deviceId sequence timestampMs capability state}
foreach key $requiredKeys {
    if {![string match *\"$key\"* $content]} {
        puts stderr "FAIL: missing required key '$key'"
        exit 1
    }
}
puts "PASS: telemetry fixture contains [llength $requiredKeys] required keys"
