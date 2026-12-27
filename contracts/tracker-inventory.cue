package tracker

import "list"

#RunIdentity: {
	owner: string
	members: [...string]
	read: {
		root: string
		steps: [...{item: string, ...}]
		calls: *[] | [...{steps: [...{item: string, ...}], ...}]
		...
	}
	let ownerID = owner
	let scopes = [read, for call in read.calls {call}]
	read: root: ownerID
	membership: #IDs & {
		expected: members
		observed: [for scope in scopes for step in scope.steps {step.item}]
	}
}

#RunListing: {
	members: [...string]
	state: #Snapshot
	scope: "all" | "open"
	limit: *0 | (int & >0)
	reply: {items: [...{id: string, kind: string, ...}], ...}
	items: list.UniqueItems & [for item in reply.items if item.kind != "guard" {item.id}]
	let selected = [for id in members if scope == "all" || state[id] != "closed" {id}]
	if limit == 0 || limit >= len(selected) {
		exact: #IDs & {expected: selected, observed: items}
	}
	if limit > 0 && limit < len(selected) {
		sized: true & (len(items) == limit)
		inScope: [...true]
		inScope: [for id in items {list.Contains(selected, id)}]
	}
}

// Batch scenarios so a tracker fixture invokes the validator once.
#TrackerObservations: {
	traces: [...#Trace]
	readiness: [...#Readiness]
	inventories: [...#RunIdentity]
	listings: [...#RunListing]
	relationshipEdits: [...#RelationshipEdit]
	allocations: [...#FormulaAllocation]
	branchEvidence: [...#BranchEvidence]
	basisHistories: [...#BasisHistory]
	choiceBoards: [...#ApprovalBoard]
	projections: [...#ProjectionFrame]
	claims: [...#ClaimProjection]
	settlementAccess: [...#SettlementAccess]
	settlementRecovery: [...#SettlementRecovery]
}

#FormulaAllocation: {
	authored: #OrderProof
	ids: [string]: string
	saved: #Edges
	let native = ids
	let observedEdges = saved
	let expectedEdges = {
		for step, needs in authored.edges {
			"\(native[step])": [for need in needs {native[need]}]
		}
	}
	oneAllocationPerStep: #IDs & {
		expected: [for key, _ in authored.edges {key}]
		observed: [for key, _ in ids {key}]
	}
	distinct: true & (len(expectedEdges) == len(ids))
	links: #EdgeAgreement & {expected: expectedEdges, observed: observedEdges}
}
