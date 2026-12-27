package tracker

import (
	"list"
	"regexp"
	"strings"
)

#ClaimSource: {
	scope: *"" | string
	step:  string
	values: [string]: string
}

// A resolved field must agree across published sources of its step. One
// source must attest to the whole combination of fields used by the line.
#ClaimInstruction: {
	sources: [...#ClaimSource]
	text: string
	let parts = [if text != "" for part in regexp.FindAllSubmatch(
		"(\\{\\{\\s*([\\w.-]+)\\.([\\w-]+)\\s*\\}\\})|[^{}]+|[{}]", text, -1) {part}]
	let refs = {for part in parts if part[1] != "" {"\(part[0])": {step: part[2], label: part[3]}}}
	let values = {for token, ref in refs {
		"\(token)": {for row in sources if row.step == ref.step
			if row.values[ref.label] != _|_ if row.values[ref.label] != "" {"\(row.values[ref.label])": true}}
	}}
	let agreed = {for token, candidates in values if len(candidates) == 1
		for value, _ in candidates if value =~ "^[A-Za-z0-9._:/@+\\-]+$" {"\(token)": value}}
	let resolved = {for token, value in agreed {
		let step = refs[token].step
		if len([for row in sources if row.step == step
			if len([for field, required in agreed if refs[field].step == step
				if (row.values[refs[field].label] & required) == _|_ {field}]) == 0 {row}]) > 0 {
			"\(token)": value
		}
	}}
	rendered: strings.Join([for part in parts {
		if part[1] != "" && resolved[part[0]] != _|_ {resolved[part[0]]}
		if !(part[1] != "" && resolved[part[0]] != _|_) {part[0]}
	}], "")
	open: [for part in parts if part[1] != "" if resolved[part[0]] == _|_ {part[0]}]
}

#ClaimView: {
	verifyUsing: *[] | [...string]
	open: *[] | [...string]
	steps: *[] | [...{item: string, claim: string, ...}]
	...
}

#ClaimProjection: {
	published: [...string]
	issued: *null | [...string]
	sources: [string]: #ClaimSource
	instructions: [string]: [...string]
	own: *null | [string, string]
	check_members: *false | bool
	run: #ClaimView & {calls: *[] | [...(#ClaimView & {item: string})]}
	let original = published
	let records = sources
	let views = {"": run, for call in run.calls {"\(call.item)": call}}
	let originalSteps = published
	if issued != null {
		inventory: #IDs & {expected: originalSteps, observed: issued}
	}
	callerInventory: #IDs & {
		expected: [for scope, _ in instructions if scope != "" {scope}]
		observed: [for call in run.calls {call.item}]
	}
	if own != null {
		ownItems: #IDs & {
			expected: [for id, _ in sources {id}]
			observed: [for row in run.steps {row.item}]
		}
		let label = own[0]
		ownValues: [for row in run.steps {
			let source = records[row.item]
			value: row.claim
			if source.values[label] == _|_ {value: own[1]}
			if source.values[label] != _|_ {value: source.values[label]}
		}]
	}
	verified: [for scope, templates in instructions {
		let view = views[scope]
		let inScope = [for id, source in records if source.scope == scope
			if list.Contains(original, id) {source}]
		let lines = [for template in templates {#ClaimInstruction & {sources: inScope, text: template}}]
		rendered: view.verifyUsing & [for line in lines {line.rendered}]
		let remaining = list.FlattenN([for line in lines {line.open}], 1)
		open: view.open & [for i, ref in remaining if len([for prior in remaining[:i] if prior == ref {prior}]) == 0 {ref}]
		if check_members {
			membership: #IDs & {
				expected: [for id, source in records if source.scope == scope {id}]
				observed: [for row in view.steps {row.item}]
			}
		}
	}]
}
