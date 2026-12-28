package tck

import (
	"list"
	"strings"
)

// Every request sent and reply received, held to the IDL type of the
// operation called: no undeclared field, every required field, every scalar,
// enum and reference of the kind declared. Optional fields may be null.
//
// This runs as its own CUE evaluation, over idl.cue and this file alone,
// because checking several hundred values beside the rest of the TCK more
// than doubles the memory one evaluation takes. The runner hands it every
// call as data:
//
//	{"typedCalls": [{"case": ..., "event": ..., "call": ..., "request": {...}, "reply": {...}}]}
//
// and hands the result, typedBreaks, back to the main evaluation, which
// requires an entry for every call observed and every entry empty.
typedCalls: [for name, docs in input if !strings.HasSuffix(name, ".jsonl") for d in docs if d.typedCalls != _|_ for c in d.typedCalls {c}]

typedBreaks: {for c in typedCalls {
	let op = surface[c.call]
	let replyKeys = [for k, _ in c.reply {k}]
	let requestKeys = [for k, _ in c.request {k}]
	let bridged = c.call == "answer-through-the-tracker" && list.Contains(requestKeys, "operation") && list.Contains(replyKeys, "response")
	"\(c.case)/\(c.event)": list.Concat([
		[for b in (#TypeBreaks & {typeId: op.requestType, data: c.request}).out {"request \(b)"}],
		[for b in (#TypeBreaks & {typeId: op.responseType, data: c.reply}).out {"reply \(b)"}],
		// What the bridge answered is held to the bridged operation's type.
		[if bridged for b in (#TypeBreaks & {typeId: surface[strings.TrimPrefix(c.request.operation, "operation.")].responseType, data: c.reply.response, at: "response"}).out {"reply \(b)"}],
	])
}}

// Where the product's replies differ from a type the IDL declares, idl.cue
// names the difference (idlDeviations) and the shape checked instead.
_deviated: {for typeId, fields in idlDeviations for name, d in fields {"\(typeId)/\(name)": d.schema}}

// A request or reply is checked against its IDL type without recursion,
// which CUE v0.11 handles unreliably (it reports a structural cycle for some
// finite recursions): every struct the value nests is a node of some level,
// each level checks its nodes' fields in place and hands the structs they
// hold to the next level. What a field may hold is worked out once per field.
#Matcher: {
	vt: _
	out: [
		if vt.kind == "scalar" if vt.scalar == "string" {string},
		if vt.kind == "scalar" if vt.scalar == "integer" {int},
		if vt.kind == "scalar" if vt.scalar == "boolean" {bool},
		if vt.kind == "scalar" if vt.scalar == "number" {number},
		if vt.kind == "enum-inline" {or(vt.values)},
		if vt.kind == "reference" {string},
		_,
	][0]
}

_leafKinds: ["scalar", "enum-inline", "reference"]
_fieldShapes: {for t in idl.types {"\(t.typeId)": [for f in t.fields
	let vt = f.valueType
	let item = [if vt.kind == "list" {vt.itemType}, if vt.kind == "map" {vt.valueType}, vt][0]
	let inner = [if vt.kind == "list" if item.kind == "map" {item.valueType}, item][0]
	let dev = [for k, d in _deviated if k == "\(t.typeId)/\(f.name)" {d}] {
	name:     f.name
	required: f.required
	shape: [
		if len(dev) > 0 {"deviated"},
		if list.Contains(_leafKinds, vt.kind) {"leaf"},
		if vt.kind == "type-ref" {"ref"},
		if vt.kind == "list" if list.Contains(_leafKinds, item.kind) {"list-leaf"},
		if vt.kind == "list" if item.kind == "type-ref" {"list-ref"},
		if vt.kind == "list" if item.kind == "map" if list.Contains(_leafKinds, inner.kind) {"list-map-leaf"},
		if vt.kind == "map" if list.Contains(_leafKinds, item.kind) {"map-leaf"},
		"unknown",
	][0]
	leaf: (#Matcher & {vt: inner}).out
	ref: [if inner.kind == "type-ref" {inner.typeId}, ""][0]
	deviation: [for d in dev {d}, _][0]
	describe: [
		if inner.kind == "scalar" {"a \(inner.scalar)"},
		if inner.kind == "enum-inline" {"one of \(strings.Join(inner.values, ", "))"},
		if inner.kind == "reference" {"a reference string"},
		"",
	][0]
}]}}

// Every field's value type is one the levels below can check.
typedShapes: [for typeId, fields in _fieldShapes for f in fields {true & (f.shape != "unknown")}]

#TypedLevel: {
	nodes: [...]
	_ns: nodes
	breaks: list.Concat([for n in _ns
		let keys = [for k, _ in n.value {k}]
		let declared = _fieldShapes[n.typeId]
		let pre = [if n.at == "" {""}, n.at + "."][0] {
		list.Concat([
			[for k in keys if !list.Contains([for f in declared {f.name}], k) {"\(pre)\(k): not declared by \(n.typeId)"}],
			[for f in declared if f.required if !list.Contains(keys, f.name) {"\(pre)\(f.name): required by \(n.typeId)"}],
			list.Concat([for f in declared if list.Contains(keys, f.name)
				let x = n.value[f.name]
				let where = pre + f.name {
				list.Concat([
					[if x == null if f.required {"\(where): null, but required"}],
					[if x != null if f.shape == "deviated" if (x & f.deviation) == _|_ {"\(where): not the shape idlDeviations names"}],
					[if x != null if f.shape == "leaf" if (x & f.leaf) == _|_ {"\(where): not \(f.describe)"}],
					[if x != null if f.shape == "ref" if (x & {...}) == _|_ {"\(where): not a \(f.ref)"}],
					[if x != null if f.shape == "map-leaf" if (x & {...}) == _|_ {"\(where): not a map"}],
					[if x != null if f.shape == "map-leaf" if (x & {...}) != _|_ for k, y in x if (y & f.leaf) == _|_ {"\(where).\(k): not \(f.describe)"}],
					[if x != null if list.Contains(["list-leaf", "list-ref", "list-map-leaf"], f.shape) if (x & [...]) == _|_ {"\(where): not a list"}],
					[if x != null if f.shape == "list-leaf" if (x & [...]) != _|_ for i, y in x if (y & f.leaf) == _|_ {"\(where)[\(i)]: not \(f.describe)"}],
					[if x != null if f.shape == "list-ref" if (x & [...]) != _|_ for i, y in x if (y & {...}) == _|_ {"\(where)[\(i)]: not a \(f.ref)"}],
					[if x != null if f.shape == "list-map-leaf" if (x & [...]) != _|_ for i, y in x if (y & {...}) == _|_ {"\(where)[\(i)]: not a map"}],
					[if x != null if f.shape == "list-map-leaf" if (x & [...]) != _|_ for i, y in x if (y & {...}) != _|_ for k, z in y if (z & f.leaf) == _|_ {"\(where)[\(i)].\(k): not \(f.describe)"}],
				])
			}]),
		])
	}])
	children: list.Concat([for n in _ns
		let keys = [for k, _ in n.value {k}]
		let pre = [if n.at == "" {""}, n.at + "."][0]
		for f in _fieldShapes[n.typeId] if list.Contains(keys, f.name)
		let x = n.value[f.name] {
		list.Concat([
			[if f.shape == "ref" if x != null if (x & {...}) != _|_ {{typeId: f.ref, value: x, at: pre + f.name}}],
			[if f.shape == "list-ref" if x != null if (x & [...]) != _|_ for i, y in x if (y & {...}) != _|_ {{typeId: f.ref, value: y, at: "\(pre)\(f.name)[\(i)]"}}],
		])
	}])
}

// The breaks of a whole request or reply against the type named. A type
// reference nests at most four deep in the IDL, so five levels hold every
// struct; the sixth must be empty, or the value is deeper than checked.
#TypeBreaks: {
	typeId: string
	data:   _
	at:     *"" | string
	_root: {"typeId": typeId, "value": data, "at": at}
	_v0: #TypedLevel & {nodes: [_root]}
	_v1: #TypedLevel & {nodes: _v0.children}
	_v2: #TypedLevel & {nodes: _v1.children}
	_v3: #TypedLevel & {nodes: _v2.children}
	_v4: #TypedLevel & {nodes: _v3.children}
	out: list.Concat([_v0.breaks, _v1.breaks, _v2.breaks, _v3.breaks, _v4.breaks, [for n in _v4.children {"\(n.at): nested deeper than the TCK checks"}]])
}

