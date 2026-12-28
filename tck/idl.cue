package tck

import (
	"list"
	"path"
	"strings"
)

// Every input is data, placed under `input` by file name, each file as the
// list of documents it holds:
//
//	cue export ./tck <files> --with-context -l input: -l 'path.Base(filename)' --list
//
// The files are the product's IDL, the product model the IDL was derived
// from, the event-structure contracts the IDL names with the witness logs
// those contracts classify, and (for a live run) the runner's report. Nothing
// of the product is copied into the TCK: the surface, the types and every
// path family are computed from those files.
input: [string]: [...]
let documents = {for name, docs in input if !strings.HasSuffix(name, ".jsonl") {"\(name)": docs[0]}}
witnessLogs: {for name, docs in input if strings.HasSuffix(name, ".jsonl") {"\(name)": docs}}
let given = [for _, value in documents {value}]
let idls = [for value in given if value.idlId != _|_ {value}]
let models = [for value in given if value.modelId != _|_ {value}]
let reports = [for value in given if value.profile != _|_ {value}]
cescInputs: [for value in given if value.cescVersion != _|_ {value}]
inputs: {
	oneIdl:          true & (len(idls) == 1)
	oneProductModel: true & (len(models) == 1)
	atMostOneReport: true & (len(reports) <= 1)
	singleDocuments: [for name, docs in input if !strings.HasSuffix(name, ".jsonl") {true & (len(docs) == 1)}]
}

// The files the IDL names, relative to the IDL's directory. The runner hands
// each to CUE until this list names nothing it has not handed over.
sourceFiles: list.Concat([
	[idl.sourceProductModel.sourceUri],
	[for c in idl.eventStructureContracts {c.sourceUri}],
	[for c in idl.eventStructureContracts for loaded in cescInputs if loaded.contractId == c.contractId
		for t in loaded.traceExpectations if t.fixtureUri != _|_ {
			path.Clean(path.Join([path.Dir(c.sourceUri), t.fixtureUri]))
		}],
])
idl:   idls[0]
model: models[0]
_report: {...}
if len(reports) == 1 {_report: reports[0]}

// The model is the IDL's own source, and the two agree on what exists.
idlSource: {
	modelId:       true & (idl.sourceProductModel.modelId == model.modelId)
	schemaVersion: true & (idl.sourceProductModel.schemaVersion == model.schemaVersion)
	let declared = [for op in idl.operations {op.operationId}]
	let contracted = [for c in model.operationContracts {c.operationId}]
	everyOperationContracted: [for id in declared {true & list.Contains(contracted, id)}]
	everyContractDeclared: [for id in contracted {true & list.Contains(declared, id)}]
	let steps = [for s in model.steps {s.stepId}]
	let journeys = [for j in model.journeys {j.journeyId}]
	tracedStepsExist: [for op in idl.operations for id in op.tracesTo.stepIds {true & list.Contains(steps, id)}]
	tracedJourneysExist: [for op in idl.operations for id in op.tracesTo.journeyIds {true & list.Contains(journeys, id)}]
	let contracts = [for c in cescInputs {c.contractId}]
	everyEventStructureGiven: [for c in idl.eventStructureContracts {true & list.Contains(contracts, c.contractId)}]
	// An operation's declared state transitions are exactly the lifecycle
	// bindings that name it.
	let bindings = [for c in model.realWorldModel.objectLifecycleContracts for b in c.poaBindings for t in b.transitionIds {
		"\(b.operationId) \(t)"
	}]
	let declaredTransitions = [for op in idl.operations if op.stateTransitions != _|_ for t in op.stateTransitions {
		"\(op.operationId) \(t.transitionId)"
	}]
	transitionsBound: [for pair in declaredTransitions {true & list.Contains(bindings, pair)}]
	bindingsDeclared: [for pair in bindings {true & list.Contains(declaredTransitions, pair)}]
	// Every step belongs to the journey that lists it.
	stepsInTheirJourney: [for j in model.journeys for id in j.stepIds {true & (_stepById[id].journeyId == j.journeyId)}]
}
_stepById: {for s in model.steps {"\(s.stepId)": s}}

_types: {for t in idl.types {"\(t.typeId)": t}}
_bridge: "operation.answer-through-the-tracker"

// The callable surface: one entry per IDL operation. An operation that traces
// only to the tracker journey is reached through the tracker bridge.
surface: {
	for op in idl.operations {
		let fields = _types[op.requestType].fields
		let answer = _types[op.responseType].fields
		let journeys = op.tracesTo.journeyIds
		let bridged = journeys == ["journey.answer-through-the-tracker"] && op.operationId != _bridge
		"\(strings.TrimPrefix(op.operationId, "operation."))": {
			operationId:  op.operationId
			requestType:  op.requestType
			responseType: op.responseType
			if bridged {route: "tracker"}
			if !bridged {route: "product"}
			request: [for f in fields {f.name}]
			requireRequest: [for f in fields if f.required {f.name}]
			response: [for f in answer {f.name}]
			requireResponse: [for f in answer if f.required {f.name}]
		}
	}
}
routes: {for name, op in surface {"\(name)": {route: op.route, request: op.request}}}

// Where the product's replies differ from a type the IDL declares, the
// difference is named here with what the TCK checks instead. Every entry is
// reported in the certificate; the TCK never edits the IDL.
idlDeviations: {
	"type.forward-to-the-tracker-response": answers: {
		declared: "a list of string-to-string maps"
		observed: "each answer is the tracker command's JSON reply, with lists, numbers and objects"
		schema: [...{[string]: _}]
	}
	"type.answer-through-the-tracker-response": response: {
		declared: "a string-to-string map"
		observed: "the bridged operation's whole response, checked against that operation's response type"
		schema: {[string]: _}
	}
}

// No id is used twice. Wherever the TCK keys by id (an obligation, the
// lifecycle of a transition, a call edge, a type), a reused id would merge
// two things into one, and one of them would go unchecked.
idsUnique: {
	operations:  list.UniqueItems & [for op in idl.operations {op.operationId}]
	types:       list.UniqueItems & [for t in idl.types {t.typeId}]
	fields:      [for t in idl.types {list.UniqueItems & [for f in t.fields {f.name}]}]
	callEdges:   list.UniqueItems & [for e in idl.operationCallGraph {"\(e.fromOperationId)->\(e.toOperationId)"}]
	journeys:    list.UniqueItems & [for j in model.journeys {j.journeyId}]
	steps:       list.UniqueItems & [for s in model.steps {s.stepId}]
	journeySteps: [for j in model.journeys {list.UniqueItems & j.stepIds}]
	contracts:   list.UniqueItems & [for c in model.operationContracts {c.operationId}]
	lifecycles:  list.UniqueItems & [for c in model.realWorldModel.objectLifecycleContracts {c.lifecycleContractId}]
	transitions: list.UniqueItems & [for c in model.realWorldModel.objectLifecycleContracts for t in c.transitions {t.transitionId}]
	forbidden: [for c in model.realWorldModel.objectLifecycleContracts if c.forbiddenTransitions != _|_ {
		list.UniqueItems & [for f in c.forbiddenTransitions {"\(f.fromState)->\(f.toState)"}]
	}]
	traces: list.UniqueItems & [for _, ts in model.traces for t in ts {t.traceId}]
	contractParts: [for c in cescInputs {
		relations:    list.UniqueItems & [for r in c.causality {r.relationId}]
		conflicts:    list.UniqueItems & [for x in c.conflicts {x.conflictId}]
		expectations: list.UniqueItems & [for t in c.traceExpectations {t.traceId}]
	}]
}

idlShape: {
	// A kind or scalar the TCK cannot check fails here, not silently later.
	let scalars = ["string", "integer", "boolean", "number"]
	knownScalars: [for t in idl.types for f in t.fields if f.valueType.kind == "scalar" {
		true & list.Contains(scalars, f.valueType.scalar)
	}]
	deviationsExist: [for typeId, fields in idlDeviations for name, _ in fields {
		true & list.Contains([for f in _types[typeId].fields {f.name}], name)
	}]
}
