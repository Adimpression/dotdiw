package tck

import "list"

// Precedence is an order on occurrences, not on operation names. A refused
// operation is still an occurrence and may precede the event that enables it.
#Order: {
	names: list.MinItems(1) & list.UniqueItems & [...string]
	after: [string]: list.UniqueItems & [...string]
	let edges = after
	validEdges: [for name, predecessors in edges for predecessor in predecessors {
		true & (list.Contains(names, name) && list.Contains(names, predecessor) && name != predecessor)
	}]
	let generated = (#LinearExtensions & {remaining: names, precedence: edges}).orders
	let unconstrained = {for event in names {"\(event)": []}}
	let permutations = (#LinearExtensions & {remaining: names, precedence: unconstrained}).orders
	let unrestricted = list.UniqueItems & permutations
	let factorial = list.Product([for i, _ in names {i + 1}])
	permutationCount: true & (len(unrestricted) == factorial)
	let selected = [
		for sequence in unrestricted {
			let rank = (#Rank & {order: sequence}).index
			if len([for item, predecessors in edges for need in predecessors if rank[need] > rank[item] {need}]) == 0 {sequence}
		},
	]
	let missed = [for sequence in selected if !list.Contains(generated, sequence) {sequence}]
	complete: true & (len(generated) == len(selected) && len(missed) == 0)
	if complete && permutationCount {schedules: list.MinItems(1) & generated}
}

// Every enabled first event is taken once. Each branch removes only that event.
// A cyclic relation has no extension and cannot satisfy #Order.
#LinearExtensions: {
	remaining: [...string]
	precedence: [string]: [...string]
	orders: [...[...string]]
	if len(remaining) == 0 {orders: [[]]}
	if len(remaining) > 0 {
		let all = remaining
		let edges = precedence
		orders: list.Concat([
			for next in all
			if len([for required in edges[next] if list.Contains(all, required) {required}]) == 0 {
				let suffixes = (#LinearExtensions & {
					remaining: [for name in all if name != next {name}]
					precedence: edges
				}).orders
				[for suffix in suffixes {list.Concat([[next], suffix])}]
			},
		])
	}
}

#Rank: {
	order: [...string]
	index: {for position, name in order {"\(name)": position}}
}
