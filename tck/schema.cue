package tck

import (
	"encoding/json"
	"list"
	"strings"
)

#Field: string | (int & >=0)
#Path: [...#Field]

// References in requests carry a concrete observation into a later call.
// CUE also uses the same paths to tie its expectations to those observations.
#Ref: {"$": [string, ...#Field]}
#Status: "completed" | "blocked" | "failed" | "accepted"
#Expectation: {
	path: #Path
	test: *"equal" | "different" | "present" | "absent" | "member" | "nonmember" | "count"
	each: *[] | #Path
	value?: _
	from?:  #Ref
}
#Event: {
	name: string
	call: string
	request: *{} | {[string]: _}
	status: *["completed"] | list.MinItems(1) & [...#Status]
	reasons: *[] | [...string]
	assert: *[] | [...#Expectation]
	// What this event realizes in the paths the IDL declares (paths.cue):
	// the model steps it takes, the lifecycle transitions it makes, the
	// event-structure classes the witness log must record for it (exactly),
	// and the declared violations the door refuses here.
	// Defaults, not optional fields: a case's tags are read without `!= _|_`
	// checks, which CUE v0.11 can decide before a comprehension adds the tag.
	steps: *[] | [...string]
	transition: *[] | [...string]
	cesc?: [...string]
	rejects: *[] | [...string]
	// Who makes the call: the case's own worker, or a second one. Where the
	// tracker's store is on this machine (profile.sharedStore) the second is
	// another process here; where the tracker is a site, another machine,
	// with a home of its own. Events that share a race are made at the same
	// moment, each by its own worker, and the case's races say what the
	// tracker may answer them.
	worker: *"first" | "second"
	race: *"" | string
}
// Events made at the same moment: how many of them the tracker took, the
// reasons it refused every other with, and the paths that hold one value
// across every reply that completed.
#Race: {
	events: list.MinItems(2) & [...string]
	completed: int & >=0
	refusedWith: *[] | [...string]
	same: *[] | [...#Path]
}
#Case: {
	events: list.MinItems(1) & [...#Event]
	facts?: {family: "pick-report", result: string}
	// How the event-structure contracts classify this case's witness log,
	// where the case declares it: valid unless it reproduces a story the
	// contracts reject.
	story?: {
		outcome: *"valid" | #Outcome
		reproduces: *[] | [...string]
		rejects: *[] | [...string]
	}
	races: *[] | [...#Race]
}
#Schedule: {
	steps: {[string]: _}
	names: list.UniqueItems & [...string]
	after: {[string]: [...string]}
	let ops = steps
	let sequenceNames = names
	let precedence = after
	order: #Order & {names: sequenceNames, after: precedence}
	complete: true & (len(names) == len(steps))
	valid: [for name in names {{value: ops[name]}}]
	count: int & >0
	count: len(order.schedules)
}

#Profile: {
	tracker:     *"reference" | string
	choices:     *true | bool
	picks:       *true | bool
	nests:       *true | bool
	messages:    *true | bool
	nativeNeeds: *true | bool
	// A scratch target check-tracker may run its scenario against.
	checks: *true | bool
	// False where the migration peer says it cannot recover allocations.
	peerRecovers: *true | bool
	adversary:   *"peer" | string
	// True where the tracker's store is on this machine, so a second worker
	// is another process here; false where the tracker is a site, so a
	// second worker is another machine.
	sharedStore: *true | bool
	// How many UTF-8 bytes of a message's text the tracker says it takes
	// whole; zero where it does not say.
	messageBytes: *0 | int & >=0
	// True where the tracker's own history keeps every unprefixed message,
	// so it refuses to expunge one; a prefixed message it still expunges.
	historyKeepsDiscussion: *false | bool
}
profile: #Profile
if _report.profile != _|_ {profile: _report.profile}
requiredOperations: [for name, _ in surface {name}]

cases: [string]: #Case

covered: [for id in requiredOperations if len([
	for scenario in cases for event in scenario.events if event.call == id {1},
]) > 0 {id}]
missing: [for id in requiredOperations if !list.Contains(covered, id) {id}]

// The runner supplies typed replies as data. In particular an exception, a
// skipped event, and a possibly successful native write are distinct from a
// verified saved state. The expected order and every check are supplied here.
observations: [string]: {
	order: [...string]
	requests: [string]: _
	replies: [string]:  _
}
if _report.observations != _|_ {observations: _report.observations}
// A report with observations is a run, and a run selects at least one case
// and says whether it meant to run them all. Without observations the
// package is a plan: nothing is selected yet, so the whole package exports
// and every gate is checked before any case runs.
_ran: _report.observations != _|_
selection: list.UniqueItems & [...string]
if _report.selection != _|_ {selection: _report.selection}
if _ran {selection: list.MinItems(1)}
if !_ran {selection: []}
requireFullCoverage: bool
if _report.requireFullCoverage != _|_ {requireFullCoverage: _report.requireFullCoverage}
if !_ran {requireFullCoverage: false}
typedBreaksReported: {[string]: [...string]}
if _report.typed != _|_ {typedBreaksReported: _report.typed}
_typedKeys: [for k, _ in typedBreaksReported {k}]
coverage: {
	if requireFullCoverage {uncovered: [] & missing}
	selected: true & (len(selection) == len(observations))
	accountedFor: [for name, _ in observations {true & list.Contains(selection, name)}]
	if requireFullCoverage {complete: true & (len(selection) == len(cases))}
}
verified: {
	for name in selection {
		let plan = cases[name]
		let observed = observations[name]
		"\(name)": {
			order: observed.order & [for event in plan.events {event.name}]
			allReplies: true & (len(observed.replies) == len(plan.events))
			allCalls:   true & (len(observed.requests) == len(plan.events))
			if plan.facts != _|_ {
				pick: #ObservedPick & {
					result:  plan.facts.result
					replies: observed.replies
				}
			}
			// Each call's request and reply against the IDL types, as the
			// typed evaluation (typed.cue) found them.
			typed: {
				for event in plan.events {
					let key = "\(name)/\(event.name)"
					"\(event.name)": {
						checked: true & list.Contains(_typedKeys, key)
						for k, breaks in typedBreaksReported if k == key for b in breaks {"\(b)": true & false}
					}
				}
			}
			results: {
				for event in plan.events {
					"\(event.name)": #CheckEvent & {
						_expect:  event
						_request: observed.requests[event.name]
						_reply:   observed.replies[event.name]
						_replies: observed.replies
					}
				}
			}
			races: {
				for index, race in plan.races {
					"\(index)": #CheckRace & {_race: race, _replies: observed.replies}
				}
			}
		}
	}
}

// What the tracker answered the events of one race: exactly as many took as
// the race says, every other was refused with one of its reasons, and what
// the takers answered agrees where the race says it must.
#CheckRace: {
	_race: #Race
	_replies: _
	let replies = _replies
	let taken = [for name in _race.events if replies[name].status == "completed" {replies[name]}]
	let others = [for name in _race.events if replies[name].status != "completed" {replies[name]}]
	completed: true & (len(taken) == _race.completed)
	refused: [for reply in others {
		true & list.Contains(["blocked", "failed"], reply.status) & list.Contains(_race.refusedWith, reply.reason)
	}]
	same: [for at in _race.same if len(taken) > 0 {
		[for reply in taken {#Agrees & {_path: at, _first: taken[0], _other: reply}}]
	}]
}

// Two replies hold one value at a path.
#Agrees: {
	_path:  #Path
	_first: _
	_other: _
	let a = #At & {data: _first, path: _path}
	let b = #At & {data: _other, path: _path}
	present: true & a.exists & b.exists
	equal:   true & (json.Marshal(a.value) == json.Marshal(b.value))
}

#At: {
	data:   _
	path:   #Path
	exists: bool
	value?: _
	if len(path) == 0 {exists: true, value: data}
	if len(path) > 0 {
		let head = path[0]
		let container = data
		let rest = list.Drop(path, 1)
		if data[head] == _|_ {exists: false}
		if data[head] != _|_ {
			let next = #At & {data: container[head], path: rest}
			exists: next.exists
			if next.exists {value: next.value}
		}
	}
}

#CheckEvent: {
	_expect: #Event
	_request: {[string]: _}
	_reply: {status: #Status, ...}
	_replies: _
	let earlier = _replies
	let current = _reply
	status: true & list.Contains(_expect.status, _reply.status)
	if len(_expect.reasons) > 0 {
		reason: true & list.Contains(_expect.reasons, _reply.reason)
	}
	assertions: {
		for index, check in _expect.assert {
			let field = strings.Join([for part in check.path {"\(part)"}], ".")
			"\(index):\(field)": #Check & {_rule: check, _result: current, _history: earlier}
		}
	}
}

#Check: {
	_rule:    #Expectation
	_result:  _
	_history: _
	let found = #At & {data: _result, path: _rule.path}
	if _rule.test == "absent" {holds: true & !found.exists}
	if _rule.test == "present" {holds: true & found.exists}
	if _rule.test != "absent" && _rule.test != "present" {
		// A value that is not there fails as a conflict, so it is listed with
		// every other failure: CUE reports an incomplete value only when no
		// conflict stands.
		present:  true & found.exists
		observed: found.value
		wanted:   _
		// The rule's own keys say which it gives: `!= _|_` on a field of a
		// rule built by comprehensions can be decided before the field
		// arrives (CUE v0.11), and the check would compare against nothing.
		let given = [for k, _ in _rule {k}]
		if list.Contains(given, "value") {wanted: _rule.value}
		if list.Contains(given, "from") {
			let source = #At & {data: _history, path: _rule.from."$"}
			wanted: source.value
		}
		if _rule.test == "equal" {holds: true & (json.Marshal(observed) == json.Marshal(wanted))}
		if _rule.test == "different" {holds: true & (json.Marshal(observed) != json.Marshal(wanted))}
		if _rule.test == "count" {holds: true & (len(observed) == wanted)}
		if _rule.test == "member" || _rule.test == "nonmember" {
			values: [...]
			if len(_rule.each) == 0 {values: observed}
			if len(_rule.each) != 0 {
				let field = _rule.each
				values: [for item in observed {(#At & {data: item, path: field}).value}]
			}
			if _rule.test == "member" {holds: true & list.Contains(values, wanted)}
			if _rule.test == "nonmember" {holds: true & !list.Contains(values, wanted)}
		}
	}
}

// A run passes when coverage, verified and storiesVerified all evaluate: any
// check that fails is an error, so the runner exports the three with this and
// a failed export is a failed run. (Forcing them here with json.Marshal made
// CUE v0.11 evaluate verified before its references had settled.)
certification: {
	// Certified: every case ran, and every path the IDL and its model declare
	// is witnessed by this tracker or acknowledged.
	certified: requireFullCoverage && len(observedPaths.summary.unaccounted) == 0
}
