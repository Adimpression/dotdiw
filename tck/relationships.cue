package tck

import (
	"list"
	"strings"
)

// The attachment and execution request is one event. The release can happen
// on either side. The exact saved parent and admission state are observed
// through POA in both the structured call and the command route.
cases: {
	for intent in ["start", "assign"] for route in ["request", "command"] {
		for order in (#Order & {
			names: ["release", "attach-execute"]
			after: {release: [], "attach-execute": []}
		}).schedules {
			let schedule = order
			let rank = (#Rank & {order: schedule}).index
			let released = rank.release < rank["attach-execute"]
			let parentRef = {"$": ["parent", "item", "id"]}
			let child = {"$": ["child", "item", "id"]}
			let approval = {"$": ["approval", "item", "id"]}
			let operation = {
				name: "attach-execute"
				if released {status: ["completed"]}
				if !released {status: #Refused}
				if route == "request" {
					call: "update-item"
					request: {id: child, parent: parentRef}
					if intent == "start" {request: {status: "in_progress"}}
					if intent == "assign" {request: {assignee: "me"}}
				}
				if route == "command" {
					call: "run-a-tracker-command"
					request: {
						terminal: false
						arguments: ["update", child, "--parent", parentRef, if intent == "start" {"--status"}, if intent == "start" {"in_progress"},
							if intent == "assign" {"--assignee"}, if intent == "assign" {"me"}]
					}
				}
			}
			let saved = {
				name: "saved", call: "show-item", request: {id: child}
				assert: [
					{
						path: ["item", "parent"]
						if released {from: parentRef}
						if !released {value: null}
					},
					{
						path: ["item", "status"]
						if released && intent == "start" {value: "in_progress"}
						if !released || intent == "assign" {value: "open"}
					},
					if intent == "assign" {{
						path: ["item", "assignee"], value: null
						if released {test: "different"}
						if !released {test: "equal"}
					}},
				]
			}
			"compound-\(route)-\(intent)-\(strings.Join(order, "-"))": {
				events: list.Concat([#Boot, [
					{name: "approval", call: "create-item", request: {title: "Approve"}},
					{name: "parent", call: "create-item", request: {title: "Coordinate"}},
					{name: "child", call: "create-item", request: {title: "Independent delivery"}},
					{name: "hold", call: "add-need", request: {id: parentRef, needs: approval}},
				], list.Concat([for event in schedule {
					if event == "release" {[{name: "release", call: "close-item", request: {id: approval}}]}
					if event == "attach-execute" {[operation, saved]}
				}])])
			}
		}
	}
}
