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
}
#Case: {events: list.MinItems(1) & [...#Event], facts?: {family: "pick-report", result: string}}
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
	adversary:   *"peer" | string
}
profile: #Profile
#OperationSignature: {
	contract: =~"^[a-f0-9]{64}$"
	route:    "product" | "tracker"
	request: list.UniqueItems & [...string]
	requireRequest: list.UniqueItems & [...string]
	response: list.UniqueItems & [...string]
	requireResponse: list.UniqueItems & [...string]
}
poaSurface?: [string]: #OperationSignature
surface: [string]:     #OperationSignature
requiredOperations: [for name, _ in surface {name}]
if poaSurface != _|_ {
	signatureAgreement: {
		count: true & (len(surface) == len(poaSurface))
		for name, contract in surface {"\(name)": contract & poaSurface[name]}
	}
}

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
selection: list.MinItems(1) & list.UniqueItems & [...string]
requireFullCoverage: bool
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
		}
	}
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
	let signature = surface[_expect.call]
	callShape: [
		for field, _ in _request {true & list.Contains(signature.request, field)},
		for field in signature.requireRequest {true & (_request[field] != _|_)},
	]
	wireShape: [
		for field, _ in current {true & list.Contains(signature.response, field)},
		for field in signature.requireResponse {true & (current[field] != _|_)},
	]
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
		observed: found.value
		wanted:   _
		if _rule.value != _|_ {wanted: _rule.value}
		if _rule.from != _|_ {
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

certification: {
	passed:    true & (len(json.Marshal(coverage)) > 0) & (len(json.Marshal(verified)) > 0)
	certified: requireFullCoverage
}
