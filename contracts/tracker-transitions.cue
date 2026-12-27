package tracker

import (
	"list"
	"strings"
)

#Observation: {
	operation: "start" | "assign" | "close" | "reopen"
	target:    string
	facts: *{} | {[string]: string}
	keepOpen: *[] | [...string]
	ordered: *false | bool
	assignment: *null | {
		requested: string
		before:    null | string
		saved:     null | string
	}
	refusal?: {
		blockers: [...string]
		transitions: [...string]
	}
	returned: {
		status: "completed" | "blocked" | "failed"
		item: *null | {id: string, ...}
		items: *[] | [...{id: string, ...}]
		closedRefs: *null | [...string]
		closedIds: *null | [...string]
		summary?: string
		...
	}
	saved: #Snapshot
}

#Admission: {
	graph:       #DependencyOrder
	before:      #Snapshot
	observation: #Observation
	let item = observation.target
	let operation = observation.operation
	let protected = observation.keepOpen
	let g = graph
	let b = before
	prerequisites: #Prerequisites & {graph: g, state: b, facts: observation.facts, target: item}
	policy: #WorkPolicy & {
		needsClear:   operation == "reopen" || len(prerequisites.direct) == 0
		membersClear: operation != "close" || len(prerequisites.members) == 0
		gatesClear:   operation == "reopen" || len(prerequisites.gates) == 0
	}
	allowed: policy.decision == "admit"
	next:    #Status
	if !allowed || operation == "assign" {next: before[item]}
	if allowed {
		observation: returned: status: "completed"
		if operation == "start" {next: "in_progress"}
		if operation == "reopen" {next: "open"}
		if operation == "close" {next: "closed"}
	}
	if !allowed {observation: returned: status: "blocked" | "failed"}
	if !allowed && observation.refusal != _|_ {
		if operation != "close" {observation: returned: status: "failed"}
		let trace = observation.refusal
		explained: true & (len([for id in trace.blockers
			if strings.Contains(observation.returned.summary, id) {id}]) > 0)
		unchangedWorkflow: [] & trace.transitions
	}
	if observation.assignment != null {
		let assignment = observation.assignment
		operationIsAssignment: true & (operation == "assign")
		if allowed {assignmentSaved: assignment.saved & assignment.requested}
		if !allowed {assignmentSaved: assignment.saved & assignment.before}
	}

	// Only an ancestor of the requested close can settle automatically.
	related: [string]: bool
	let relatedToRequest = related
	let applicable = prerequisites.applicability.active
	related: {
		for id, task in graph.tasks {
			"\(id)": id == item ||
				len([for member in task.members if applicable[member] && relatedToRequest[member] {member}]) > 0
		}
	}
	finished: [string]: bool
	let done = finished
	let choices = observation.facts
	finished: {
		for id, task in graph.tasks {
			// Completion of a prior handoff has already consumed its needs.
			if before[id] == "closed" {
				"\(id)": len([for member in task.members if applicable[member] && !done[member] {member}]) == 0
			}
			if before[id] != "closed" {
				if id == item {"\(id)": allowed && operation == "close"}
				if id != item {
					let candidate = allowed && operation == "close" && task.auto &&
					related[id] && !list.Contains(protected, id)
					if !candidate {"\(id)": false}
					if candidate {
						let requirements = #WorkRequirements & {graph: g, facts: choices, target: id}
						let required = [for member in task.members if applicable[member] && !done[member] {member},
							for need in requirements.needs if !done[need] {need},
							for member in task.stage if applicable[member] && !done[member] {member}]
						"\(id)": len(required) == 0 && len(requirements.gates) == 0
					}
				}
			}
		}
	}

	expected: #Snapshot
	expected: "\(item)": next
	expected: {
		for id, _ in graph.tasks if id != item {
			if allowed && operation == "close" && finished[id] {"\(id)": "closed"}
			if !(allowed && operation == "close" && finished[id]) {"\(id)": before[id]}
		}
	}
	witness: [
		if allowed && operation != "close" {item},
		for id, status in expected if operation == "close" && status == "closed" && before[id] != "closed" {id},
	]
	let reply = observation.returned
	returnedIDs: [...string]
	if operation == "close" {
		if reply.closedRefs != null {returnedIDs: reply.closedRefs}
		if reply.closedRefs == null {
			if reply.closedIds == null {returnedIDs: []}
			if reply.closedIds != null {returnedIDs: reply.closedIds}
		}
	}
	if operation != "close" {
		if reply.status != "completed" {returnedIDs: []}
		if reply.status == "completed" {
			if reply.item != null {returnedIDs: [reply.item.id]}
			if reply.item == null {returnedIDs: [for row in reply.items {row.id}]}
		}
	}
	receiptCheck: #IDs & {expected: witness, observed: returnedIDs}
	if observation.ordered && operation == "close" {
		let positions = {for i, id in returnedIDs {"\(id)": i}}
		let witnessed = returnedIDs
		witnessOrder: [...true]
		witnessOrder: [for id in witnessed for member in graph.tasks[id].members
			if list.Contains(witnessed, member) {positions[member] < positions[id]}]
	}
	savedStateCheck: {
		complete: true & (len(before) == len(graph.tasks) &&
			len(observation.saved) == len(graph.tasks))
		matches: [...true]
		matches: [for id, status in expected {observation.saved[id] == status}]
	}
}

#Trace: {
	graph:   #DependencyOrder
	initial: #Snapshot
	events: [...#Observation]
	fresh: *false | bool
	if fresh {
		initiallyOpen: [...true]
		initiallyOpen: [for id, _ in graph.tasks {initial[id] == "open"}]
	}
	let g = graph
	let snapshots = [initial, for event in events {event.saved}]
	checks: [for i, event in events {
		#Admission & {graph: g, before: snapshots[i], observation: event}
	}]
}
