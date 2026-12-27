package tracker

import "list"

// Containment and completion have different orientations. A leaf inherits
// from its caller, while completing that caller requires the leaf.
#ScopeRoutes: {
	parent?: string
	caller?: string
	run?:    string
}

#ScopeOrder: {
	tasks: [string]: #Task
	let nodes = tasks
	proof: #OrderProof & {
		edges: {for id, item in nodes {"\(id)": [for _, owner in item.scope {owner}]}}
		ranks: {for id, item in nodes {"\(id)": item.scopeRank}}
	}
	ancestors: [string]: [string]: true
	let inherited = ancestors
	ancestors: {
		for id, item in tasks {
			"\(id)": {
				for _, owner in item.scope {
					"\(owner)": true
					for ancestor, _ in inherited[owner] {"\(ancestor)": true}
				}
			}
		}
	}
}

#AggregateMembership: {
	tasks: [string]: #Task
	descendants: [string]: [string]: true
	let required = descendants
	descendants: {
		for id, item in tasks {
			"\(id)": {
				for member in item.members {
					"\(member)": true
					for nested, _ in required[member] {"\(nested)": true}
				}
			}
		}
	}
}

#WorkRequirements: {
	graph:  #DependencyOrder
	target: string
	facts: [string]: string
	let nodes = graph.tasks
	let item = nodes[target]
	let outcomes = facts
	_scope: #ScopeOrder & {tasks: nodes}
	_membership: #AggregateMembership & {tasks: nodes}
	// An inherited requirement may name the work itself or an aggregate
	// it must finish. Exempt that edge for its members, never for siblings
	// or for a prerequisite declared on the target itself.
	needs: [
		for need in item.needs {need},
		for owner, _ in _scope.ancestors[target] for need in nodes[owner].needs
		if need != target if !list.Contains([for member, _ in _membership.descendants[need] {member}], target) {need},
	]
	gateChecks: [
		#GateRequirements & {facts: outcomes, gates: item.gates, branch: item.branch},
		for owner, _ in _scope.ancestors[target] {
			#GateRequirements & {facts: outcomes, gates: nodes[owner].gates, branch: nodes[owner].branch}
		},
	]
	gates: list.FlattenN([for check in gateChecks {check.pending}], 1)
}
