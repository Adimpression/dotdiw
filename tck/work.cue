package tck

import (
	"list"
	"strings"
)

#Boot: [
	{name: "adopt", call: "adopt-a-repository", request: {prefix: {"$": ["context", "prefix"]}}},
	{name: "describe", call: "describe-tracker"
		assert: [{path: ["info", "name"], test: "present"}]},
]
// The probe also describes the migration peer, whose capabilities decide
// what the migration cases expect of it.
probe: list.Concat([#Boot, [{name: "describe-peer", call: "describe-tracker", request: {tracker: profile.adversary}}]])

#Refused: ["blocked", "failed"]

// Where there is a real prerequisite, make every legal ordering of the first
// readiness read, the release, and the attempted mutation. Each attempt has
// an exact read after it and each refusal has a success control.
cases: {
	for action in ["start", "close"] {
		let timeline = #Schedule & {
			names: ["release", "ready", "attempt"]
			after: {release: [], ready: [], attempt: []}
			steps: {release: true, ready: true, attempt: true}
		}
		for order in timeline.order.schedules {
			let sequence = order
			let at = (#Rank & {order: sequence}).index
			let needWasClosed = at.release < at.attempt
			let intent = action
			let transition = #WorkTransition & {
				before:      "open", action:     intent, prerequisiteDone: needWasClosed
				ownerAllows: true, childrenDone: true
			}
			let admitted = transition.admitted
			let eligibleAtRead = at.release < at.ready && !(admitted && at.attempt < at.ready)
			let item = {"$": ["target", "item", "id"]}
			let prerequisite = {"$": ["prerequisite", "item", "id"]}
			let candidate = {
				release: {name: "release", call: "close-item", request: {id: prerequisite}}
				ready: {
					name: "ready", call: "ready-items"
					assert: [{
						path: ["items"], each: ["id"], from: item
						if eligibleAtRead {test: "member"}
						if !eligibleAtRead {test: "nonmember"}
					}]
				}
				attempt: {
					name: "attempt"
					request: {id: item}
					if action == "start" {call: "update-item", request: {status: "in_progress"}}
					if action == "close" {call: "close-item", request: {closeReason: "TCK completion"}}
					if admitted {status: ["completed"]}
					if !admitted {status: #Refused}
				}
			}
			"prerequisite-\(action)-\(strings.Join(order, "-"))": {
				events: list.Concat([#Boot, [
					{name: "prerequisite", call: "create-item", request: {title: "Approval"}},
					{name: "target", call: "create-item", request: {title: "Delivery", priority: 1, description: "TCK delivery"}},
					{name: "link", call: "add-need", request: {id: item, needs: prerequisite}},
				], [for event in order {candidate[event]}], [
					{name: "saved", call: "show-item", request: {id: item}, assert: [
						{path: ["item", "priority"], value: 1},
						{path: ["item", "description"], value: "TCK delivery"},
						{
							path: ["item", "status"]
							value: transition.after
						},
					]},
					if !admitted {
						{name: "retry", call: candidate.attempt.call, request: candidate.attempt.request}
					},
					if !admitted {
						{name: "after-retry", call: "show-item", request: {id: item}, assert: [{
							path: ["item", "status"]
							if action == "close" {value: "closed"}
							if action == "start" {value: "in_progress"}
						}]}
					},
				]])
			}
		}
	}
}

// Native parent-child edges have their own lifecycle. A child blocks its
// parent's close while open, and reads after a refused close must agree.
cases: {
	for order in (#Order & {
		names: ["child-close", "parent-close"]
		after: {"child-close": [], "parent-close": []}
	}).schedules {
		let sequence = order
		let at = (#Rank & {order: sequence}).index
		let childFirst = at["child-close"] < at["parent-close"]
		let parentRef = {"$": ["parent", "item", "id"]}
		let child = {"$": ["child", "item", "id"]}
		let moves = {
			"child-close": {name: "child-close", call: "close-item", request: {id: child}}
			"parent-close": {
				name: "parent-close", call: "close-item", request: {id: parentRef}
				if childFirst {status: ["completed"]}
				if !childFirst {status: #Refused}
			}
		}
		"native-tree-\(strings.Join(order, "-"))": {
			events: list.Concat([#Boot, [
				{name: "parent", call: "create-item", request: {title: "Root task"}},
				{name: "child", call: "create-item", request: {title: "Child task", parent: parentRef}},
				{name: "tree", call: "list-items", request: {scope: "all", parent: parentRef}, assert: [
					{path: ["items"], test: "member", each: ["id"], from: child},
				]},
			], list.Concat([for event in order {
				[moves[event], if event == "parent-close" {
					{name: "parent-after-close", call: "show-item", request: {id: parentRef}, assert: [{
						path: ["item", "status"]
						if childFirst {value: "closed"}
						if !childFirst {value: "open"}
					}]}
				}]
			}]), [
				{name: "settle", call: "close-item", request: {id: parentRef}},
				{name: "settled", call: "show-item", request: {id: parentRef}
					assert: [{path: ["item", "status"], value: "closed"}]},
			]])
		}
	}
}

cases: "relationship-round-trip": {
	let a = {"$": ["a", "item", "id"]}
	let b = {"$": ["b", "item", "id"]}
	events: list.Concat([#Boot, [
		{name: "a", call: "create-item", request: {title: "Prerequisite"}},
		{name: "b", call: "create-item", request: {title: "Dependent"}},
		{name: "link", call: "add-need", request: {id: b, needs: a}},
		{name: "same-link", call: "add-need", request: {id: b, needs: a}},
		{name: "cycle", call: "add-need", request: {id: a, needs: b}, status: #Refused, reasons: ["cycle"]},
		{name: "check-a", call: "show-item", request: {id: a}, assert: [{path: ["item", "needs"], value: []}]},
		{name: "check-b", call: "show-item", request: {id: b}, assert: [
			{path: ["item", "needs"], test: "count", value: 1},
			{path: ["item", "needs", 0], from: a},
		]},
		{name: "unlink", call: "update-item", request: {id: b, dropNeeds: [a]}},
		{name: "saved", call: "show-item", request: {id: b}, assert: [{path: ["item", "needs"], value: []}]},
	]])
}
