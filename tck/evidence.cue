package tck

import (
	"list"
	"strings"
)

// Closing and recording values are deliberately unordered.
cases: {
	for guarded in [false, true] {
		for order in (#Order & {names: ["close", "write"], after: {close: [], write: []}}).schedules {
			let sequence = order
			let at = (#Rank & {order: sequence}).index
			let isOpen = at.write < at.close
			let mustBeOpen = guarded
			let policy = #GuardedValue & {open: isOpen, requireOpen: mustBeOpen, before: "prior", proposal: "next"}
			let item = {"$": ["made", "stepIds", 0]}
			let action = {
				close: {name: "close", call: "close-item", request: {id: item}}
				write: {
					name: "write", call: "record-values"
					request: {id: item, requireOpen: guarded, values: [{label: "result", text: "next"}]}
					if policy.accepted {status: ["completed"]}
					if !policy.accepted {status: #Refused, reasons: ["step-closed"]}
				}
			}
			"claim-write-guarded-\(guarded)-\(strings.Join(order, "-"))": {
				events: list.Concat([#Boot, [
					{name: "made", call: "pour-steps", request: {
						title: "Claim run", formulaRef: "mol-tck-claim"
						steps: [{id: "step", title: "Claimed step", claim: {statement: "Result {{ result }}", slots: ["result"]}}]
					}},
					{name: "prior", call: "record-claim", request: {id: item, values: [{label: "result", text: "prior"}]}},
				], [for name in order {action[name]}], [
					{name: "stored", call: "show-item", request: {id: item}, assert: [
						{path: ["item", "values", 0, "text"], value: policy.after},
						{path: ["item", "status"], value: "closed"},
					]},
					{name: "read", call: "read-run", request: {id: item}, assert: [
						{path: ["run", "steps", 0, "claim"], value: "Result \(policy.after)"},
					]},
					{name: "journey", call: "record-what-a-step-found", request: {id: item}, assert: [
						{path: ["run", "steps", 0, "claim"], value: "Result \(policy.after)"},
					]},
				]])
			}
		}
	}
}

// A concurrent edit can occur before, between, or after an issue/read check.
cases: {
	for relevant in [false, true] {
		for order in (#Order & {names: ["read", "edit", "compare"], after: {read: [], edit: [], compare: ["read"]}}).schedules {
			let sequence = order
			let at = (#Rank & {order: sequence}).index
			let current = !relevant || at.edit < at.read || at.compare < at.edit
			let target = {"$": ["target", "item", "id"]}
			let other = {"$": ["other", "item", "id"]}
			let etag = {"$": ["read", "item", "etag"]}
			let event = {
				read: {name: "read", call: "show-item", request: {id: target}, assert: [
					{path: ["item", "etag"], test: "present"},
				]}
				edit: {
					name: "edit", call: "update-item", request: {title: "Revised"}
					if relevant {request: {id: target}}
					if !relevant {request: {id: other}}
				}
				compare: {
					name: "compare", call: "compare-what-was-read", request: {etags: [etag]}
					if current {status: ["completed"]}
					if !current {status: #Refused, reasons: ["changed-since-read"]}
				}
			}
			"item-revision-relevant-\(relevant)-\(strings.Join(order, "-"))": {
				events: list.Concat([#Boot, [
					{name: "target", call: "create-item", request: {title: "Target"}},
					{name: "other", call: "create-item", request: {title: "Unrelated"}},
				], [for name in order {event[name]}], [
					{name: "confirmed", call: "show-item", request: {id: target}, assert: [{
						path: ["item", "title"]
						if relevant {value: "Revised"}
						if !relevant {value: "Target"}
					}]},
				]])
			}
		}
	}
}
