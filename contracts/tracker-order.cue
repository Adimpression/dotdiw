package tracker

// Edges point from an item to its prerequisite. Ranks witness order only.
import "list"

#Task: {
	rank: int & >=0
	needs: [...string]
	members: *[] | [...string]
	stage: *[] | [...string]
	branch: *null | #Gate
	auto:   *false | bool
	gates: *[] | [...#Gate]
	scope:     #ScopeRoutes
	scopeRank: *0 | (int & >=0)
}

#Gate: {
	decision: string
	outcome:  string
}

#DependencyOrder: {
	tasks: [string]: #Task
	let nodes = tasks
	proof: #OrderProof & {
		edges: {for id, item in nodes {"\(id)": list.Concat([item.needs, item.members, item.stage])}}
		ranks: {for id, item in nodes {"\(id)": item.rank}}
	}
}

#Edges: [string]: [...string]

#OrderProof: {
	edges: #Edges
	ranks: [string]: int & >=0
	complete: true & (len(edges) == len(ranks))
	ordered: [...true]
	ordered: [for item, needs in edges {
		ranks[item] >= 0
	}, for item, needs in edges for need in needs {ranks[need] < ranks[item]}]
}

// A cyclic proposal must supply an actual closed walk in the proposed graph.
#CycleProof: {
	edges: #Edges
	path: list.MinItems(2) & [...string]
	loop: true & (path[0] == path[len(path)-1])
	links: [...true]
	links: [for i, item in path if i+1 < len(path) {list.Contains(edges[item], path[i+1])}]
}

#RelationshipEdit: {
	proposed: #Edges
	before:   #Edges
	saved:    #Edges

	proof: ({
		kind: "ordered"
		ranks: [string]: int & >=0
	} | {
		kind: "cycle"
		path: [...string]
	})
	returned: "completed" | "blocked" | "failed"
	want:     #Edges
	let proposal = proposed
	let after = saved
	let promised = want
	if proof.kind == "ordered" {
		ordered: #OrderProof & {edges: proposal, ranks: proof.ranks}
		returned: "completed"
		want:     proposed
	}
	if proof.kind == "cycle" {
		cycle: #CycleProof & {edges: proposal, path: proof.path}
		returned: "blocked" | "failed"
		want:     before
	}
	unchangedOutsideEdit: #EdgeAgreement & {expected: promised, observed: after}
}

#EdgeAgreement: {
	expected: #Edges
	observed: #Edges
	complete: true & (len(expected) == len(observed))
	let actual = observed
	agrees: [...#IDs]
	agrees: [for key, values in expected {{expected: values, observed: actual[key]}}]
}

#IDs: {
	expected: list.UniqueItems & [...string]
	observed: list.UniqueItems & [...string]
	complete: true & (len(expected) == len(observed))
	present: [...true]
	present: [for id in expected {list.Contains(observed, id)}]
}
