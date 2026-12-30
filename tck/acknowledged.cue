package tck

// Paths no case witnesses, each with why. An acknowledgment a planned case
// witnesses after all is stale and fails the plan (plannedPaths.stale), and
// one naming no path fails it too (plannedPaths.unknown).

acknowledgedKinds: {
	call: reason: "The door answers each call with one reply and reports no call it made in turn, so a call-graph edge is not observable. Its closure is still checked as a strict partial order (callOrder), and it admits the transitions a call makes through the operations it calls."
	unrealizable: reason: "Listed in `unrealizable` (paths.cue), each with why no operation can take the step."
}

_contract: "cesc:cesc.named-work-found-its-procedure"
_neverCommits: "dotdiw never commits: commit-formula answers blocked with the command for the worker to run (postcondition: \"dotdiw did not make the commit\"), and describe-and-check answers blocked while the formula is uncommitted. The worker's commit is not a POA call."
_keepsNames: "Every tracker keeps a pour's name, so a tracker that passes never refuses one for lacking it: the door answers name-unsupported only for an adapter written before named runs."
_noEarlierLayout: "No operation creates the layout an earlier adoption left: undo-earlier-adoption finds nothing to put right in a repository the TCK adopts."

acknowledged: {
	"journey:write-a-procedure-down/0": reason:             _neverCommits
	"trace:trace.formula-written-after-repeating": reason: _neverCommits
	"transition:transition.formula-findable-to-held": reason: _neverCommits
	"walk:lifecycle.formula/0": reason:                      _neverCommits
	"forbidden:lifecycle.formula:repeated->held": reason:   "Holding a formula nobody wrote through dotdiw takes a commit made outside the door."
	"forbidden:lifecycle.formula:written->held": reason:    "Holding a formula before the index finds it takes a commit made outside the door; the door lists a formula the moment it is written."
	"transition:transition.repository-carrying-earlier-adoption-to-adopted": reason: _noEarlierLayout
	"walk:lifecycle.repository/1": reason:                                         _noEarlierLayout
	"forbidden:lifecycle.repository:unadopted->carrying-earlier-adoption": reason:  _noEarlierLayout
	"forbidden:lifecycle.work:intended->done": reason: "Work enters the tracker only through name-the-work, so work never named has no item to close."
	"reason:pour-procedure/name-unsupported": reason: _keepsNames
	"reason:pour-steps/name-unsupported": reason:     _keepsNames

	"trace:antitrace.coincidence-surfaces": reason:      "Accepted by design, not refused: the model records the trade (a coincidence costs a glance, silence would cost the mechanism), and matching by example titles has nothing to refuse."
	"trace:antitrace.adoption-reached-outside": reason:  "About what adoption states it does on the worker's behalf: no reply reports writes outside the repository for a case to compare."
	"trace:antitrace.tracker-named-itself": reason:      "Historical, fixed in 0.2.0 when dotdiw took over --version: no operation reports a tracker's name for itself."
	"trace:antitrace.formulas-moved-to-the-trackers-directory": reason: "Historical: about an answer given in prose, not about a call's reply."
	"trace:antitrace.proved-by-what-is-gone": reason:    "Needs the evidence a claim points at deleted outside the door after the claim was made."

	"\(_contract)/class/pick_report": reason: "Logged only when record-the-pick reports on a run that pour-procedure poured from a formula with a pick step: the TCK fixtures have no such formula, and the pick cases pour through pour-steps."
	"\(_contract)/antitrace.run-closed-before-its-steps": reason: "The door derives everyStepClosed from the step closes it logged, so it cannot log a completed run with no step close."
	"\(_contract)/antitrace.run-closed-by-an-older-witness": reason: "The door always records everyStepClosed; the trace is an older witness format."
}
