package tck

import "list"

if profile.messages {
	cases: "discussion-identity": {
		let task = {"$": ["task", "item", "id"]}
		let other = {"$": ["other", "item", "id"]}
		let comment = {"$": ["post", "message", "messageId"]}
		events: list.Concat([#Boot, [
			{name: "task", call: "create-item", request: {title: "Discussion"}},
			{name: "other", call: "create-item", request: {title: "Other discussion"}},
			{name: "close", call: "close-item", request: {id: task}},
			{name: "post", call: "add-message", request: {id: task, submissionId: "post-1", body: "Reviewed"}
				assert: [{path: ["message", "body"], value: "Reviewed"}, {path: ["message", "author", "name"], test: "present"}]},
			{name: "retry", call: "write-item-message", request: {id: task, submissionId: "post-1", body: "Reviewed"}
				assert: [{path: ["message", "messageId"], from: comment}]},
			{name: "conflict", call: "add-message", request: {id: task, submissionId: "post-1", body: "Replacement"}
				status: #Refused, reasons: ["submission-conflict"]},
			{name: "page", call: "list-messages", request: {id: task, limit: 1}, assert: [
				{path: ["messages"], test: "count", value: 1},
				{path: ["messages", 0, "messageId"], from: comment},
			]},
			{name: "exact", call: "get-message", request: {id: task, messageId: comment}
				assert: [{path: ["message", "itemId"], from: task}, {path: ["message", "body"], value: "Reviewed"}]},
			{name: "separate", call: "read-item-messages", request: {id: other, messageId: comment}
				assert: [{path: ["messages"], value: []}]},
			{name: "second", call: "add-message", request: {id: task, submissionId: "post-2", body: "One more reply"}
				assert: [{path: ["message", "messageId"], test: "different", from: comment}]},
			{name: "history", call: "read-item-messages", request: {id: task}
				assert: [{path: ["messages"], test: "count", value: 2}]},
			{name: "unread", call: "read-new-messages", request: {id: task, limit: 1}, assert: [
				{path: ["messages"], test: "count", value: 1},
				{path: ["messages", 0, "messageId"], from: comment},
			]},
			{name: "mark", call: "mark-messages-read", request: {id: task, limit: 1}, assert: [
				{path: ["markedCount"], value: 1},
				{path: ["messages", 0, "messageId"], from: comment},
			]},
			{name: "remaining", call: "read-new-messages", request: {id: task}, assert: [
				{path: ["messages"], test: "count", value: 1},
				{path: ["messages", 0, "messageId"], from: {"$": ["second", "message", "messageId"]}},
			]},
			{name: "native-read-marker", call: "read-item-messages", request: {id: task}
				assert: [{path: ["messages"], test: "count", value: 3}]},
		]])
	}
}
if !profile.messages {
	cases: "discussion-unsupported": {
		let task = {"$": ["task", "item", "id"]}
		events: list.Concat([#Boot, [
			{name: "task", call: "create-item", request: {title: "Discussion"}},
			{name: "post", call: "add-message", request: {id: task, submissionId: "post-1", body: "Reviewed"}
				status: #Refused, reasons: ["unsupported"]},
			{name: "native-post", call: "write-item-message", request: {id: task, submissionId: "post-1", body: "Reviewed"}
				status: #Refused, reasons: ["unsupported"]},
			{name: "page", call: "list-messages", request: {id: task}, status: #Refused, reasons: ["unsupported"]},
			{name: "exact", call: "get-message", request: {id: task, messageId: "absent"}, status: #Refused, reasons: ["unsupported"]},
			{name: "native-read", call: "read-item-messages", request: {id: task}, status: #Refused, reasons: ["unsupported"]},
			{name: "unread", call: "read-new-messages", request: {id: task}, status: #Refused, reasons: ["unsupported"]},
			{name: "mark", call: "mark-messages-read", request: {id: task}, status: #Refused, reasons: ["unsupported"]},
		]])
	}
}
