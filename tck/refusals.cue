package tck

import (
	"list"
	"strings"
)

// Refusals generated from the IDL. Every reason an operation's reply declares
// is an obligation (paths.cue). Where a reason can be provoked the same way
// for every operation that declares it, one case provokes it for all of them.

// The operations a capability is needed for. A tracker that lacks one answers
// them only as unsupported (decisions.cue).
_capabilityOps: {
	messages: ["add-message", "get-message", "list-messages", "write-item-message", "read-item-messages", "read-new-messages", "mark-messages-read", "expunge-message", "expunge-item-message"]
	choices: ["record-choice", "record-the-choice"]
	picks: ["record-pick", "record-the-pick"]
}
// The reasons that say by name that a capability is missing.
_lackReasons: {messages: [], choices: ["choice-unsupported"], picks: ["pick-unsupported"]}

_declaredReasons: {for op in idl.operations {
	"\(strings.TrimPrefix(op.operationId, "operation."))": [
		for f in _types[op.responseType].fields if f.name == "reason" if f.valueType.kind == "enum-inline"
		for v in f.valueType.values {v}]
}}
_inProfileOps: [for op, _ in _declaredReasons
	if len([for c, ops in _capabilityOps if !profile[c] if list.Contains(ops, op) {c}]) == 0 {op}]
_shortOps: {for op in idl.operations {"\(strings.TrimPrefix(op.operationId, "operation."))": op}}

// A value of a declared type that is well formed and names nothing: a list
// holds one placeholder item, a type one level deep holds its required
// fields.
#Placeholder: {
	type: _
	let t = type
	value: [
		if t.kind == "scalar" if t.scalar == "integer" {1},
		if t.kind == "scalar" if t.scalar == "boolean" {false},
		if t.kind == "scalar" {"tck"},
		if t.kind == "enum-inline" {t.values[0]},
		if t.kind == "reference" {"missing"},
		if t.kind == "list" {[(#Leaf & {type: t.itemType}).value]},
		if t.kind == "type-ref" {(#Leaf & {type: t}).value},
		{},
	][0]
}
#Leaf: {
	type: _
	let t = type
	value: [
		if t.kind == "scalar" if t.scalar == "integer" {1},
		if t.kind == "scalar" if t.scalar == "boolean" {false},
		if t.kind == "scalar" {"tck"},
		if t.kind == "enum-inline" {t.values[0]},
		if t.kind == "reference" {"missing"},
		if t.kind == "type-ref" {{
			for f in _types[t.typeId].fields if f.required if f.valueType.kind == "scalar" {"\(f.name)": "tck"}
		}},
		{},
	][0]
}

// Values the product checks before it looks an item up, where the IDL types
// the field as a plain string: a placeholder there is refused as malformed.
_checkedFirst: {for op, _ in _shortOps {"\(op)": {}}} & {"record-pick": {result: "undetermined"}}

cases: "refusal-item-not-found": {
	events: list.Concat([#Boot, [
		// Each operation that declares the reason, aimed at an id that names
		// no item. The runner supplies the root.
		for op in _inProfileOps if list.Contains(_declaredReasons[op], "item-not-found") {
			name: op, call: op
			// An operation whose id is optional is aimed at the missing id too:
			// without it, it reads the whole workspace and finds nothing amiss.
			request: {for f in _types[_shortOps[op].requestType].fields if f.required || f.name == "id" if f.name != "root" {
				"\(f.name)": [
					if list.Contains([for k, _ in _checkedFirst[op] {k}], f.name) {_checkedFirst[op][f.name]},
					if f.name == "id" {"missing"},
					(#Placeholder & {type: f.valueType}).value,
				][0]
			}}
			status: #Refused, reasons: ["item-not-found"]
		},
		// The malformed value itself, written by hand.
		if profile.picks {
			name: "record-pick-malformed", call: "record-pick", request: {id: "missing", result: "tck", basis: "tck"}
			status: #Refused, reasons: ["bad-pick"]
		},
	]])
}

// Each operation that declares no-workspace, called in a checkout nothing has
// adopted. Left out: adoption, which makes the workspace there; describing
// the tracker, which the runner always names, so no workspace is needed to
// find it; and pouring, which checks its formula first.
_workspaceFree: ["adopt-repository", "describe-tracker", "pour-procedure"]
cases: "refusal-no-workspace": {
	events: [
		for op in _inProfileOps if !list.Contains(_workspaceFree, op) if list.Contains(_declaredReasons[op], "no-workspace") {
			name: op, call: op
			request: {for f in _types[_shortOps[op].requestType].fields if f.required if f.name != "root" {
				"\(f.name)": [
					if list.Contains([for k, _ in _checkedFirst[op] {k}], f.name) {_checkedFirst[op][f.name]},
					if f.name == "id" {"missing"},
					(#Placeholder & {type: f.valueType}).value,
				][0]
			}}
			status: #Refused, reasons: ["no-workspace"]
		},
		// Written by hand: a formula that names no steps.
		{name: "pour-procedure-unknown", call: "pour-procedure", request: {ident: "tck"}, status: #Refused, reasons: ["no-steps"]},
	]
}

// Reasons the tracker's profile decides: one that has a capability never
// refuses for lacking it, and one that lacks it answers what needs it only as
// unsupported.
profileAcknowledged: {
	for c, ops in _capabilityOps for id, o in obligations if o.kind == "reason" {
		let parts = strings.Split(o.ref, "/")
		if profile[c] if list.Contains(_lackReasons[c], parts[1]) {
			"\(id)": reason: "The tracker has \(c), so it never refuses for lacking them."
		}
		if !profile[c] if list.Contains(ops, parts[0]) if parts[1] != "unsupported" {
			"\(id)": reason: "The tracker declares no \(c)."
		}
	}
}
