package tck

// The product surface this TCK certifies. Changes here must agree with the POA
// manifest supplied by the product. These are the calls the CUE plans can make.
surface: {
	"add-message": {
		contract: "871b9a26c26ef3291aff2fb00daecffe648e78f9fb9ca1a4601676b8cb4e3bc3"
		route:    "product"
		request: ["body", "correlationId", "id", "json", "root", "sourceRefs", "submissionId", "taskMessageRef", "tracker", "workRef"]
		requireRequest: ["body", "id", "submissionId"]
		response: ["exitCode", "message", "openQuestionRefs", "reason", "resultRefs", "status", "submissionId", "summary"]
		requireResponse: ["status", "summary"]
	}
	"add-need": {
		contract: "564d7fd62ec9e31792a26848d31ada6963b3f8e822daa609ae6c2407809bc52e"
		route:    "tracker"
		request: ["correlationId", "id", "needs", "root", "sourceRefs", "tracker", "trackerRef", "workRef"]
		requireRequest: ["id", "needs"]
		response: ["edge", "exitCode", "openQuestionRefs", "reason", "resultRefs", "status", "summary", "tracker"]
		requireResponse: ["status", "summary"]
	}
	"adopt-a-repository": {
		contract: "a357b3e29a8aafcbfd29a28ff49c8d5547b6fc89503a0ab1eeae43e915ed4c19"
		route:    "product"
		request: ["conventionsRef", "correlationId", "prefix", "repositoryRef", "root", "sourceRefs", "tracker"]
		requireRequest: ["root"]
		response: ["exitCode", "openQuestionRefs", "resultRefs", "status", "summary", "workspace"]
		requireResponse: ["status", "summary"]
	}
	"adopt-repository": {
		contract: "00ab85b676c60ddae8c293e018ec2b7c12fc99a76b7afe3d9953bd08cb26ba05"
		route:    "product"
		request: ["correlationId", "prefix", "quiet", "repositoryRef", "root", "sourceRefs", "tracker"]
		requireRequest: ["root"]
		response: ["actor", "created", "exitCode", "openQuestionRefs", "reason", "resultRefs", "status", "summary", "tracker", "workspace"]
		requireResponse: ["status", "summary"]
	}
	"answer-through-a-formula-provider": {
		contract: "393273d73df9005aa5be13ccba2a965645cc983554029a640f19cbccc6d58fad"
		route:    "product"
		request: ["action", "correlationId", "formulaManagementProviderRef", "formulaRef", "location", "module", "name", "root", "sourceRefs"]
		requireRequest: ["action"]
		response: ["clashing", "exitCode", "openQuestionRefs", "provider", "providers", "reason", "resultRefs", "status", "summary"]
		requireResponse: ["status", "summary"]
	}
	"answer-through-the-tracker": {
		contract: "c4405630be8220d477080150af3f99d145c77090672c158eb5c41a566828248f"
		route:    "product"
		request: ["correlationId", "moleculeRef", "operation", "request", "root", "sourceRefs", "tracker", "trackerAdapterRef", "trackerRef", "workRef"]
		requireRequest: ["operation"]
		response: ["exitCode", "openQuestionRefs", "reason", "response", "resultRefs", "status", "summary"]
		requireResponse: ["status", "summary"]
	}
	"check-tracker": {
		contract: "c11572880cc6123650e89cf77763f47091332f9120b14b6b4b9026f934000e78"
		route:    "product"
		request: ["correlationId", "name", "path", "root", "sourceRefs", "trackerAdapterRef", "trackerRef"]
		requireRequest: ["name"]
		response: ["exitCode", "openQuestionRefs", "passed", "reason", "resultRefs", "results", "status", "summary"]
		requireResponse: ["status", "summary"]
	}
	"choose-a-tracker": {
		contract: "6cd1b4c9af3d641e94a188374198c22664965bca866e71219f6d0c7ed5447595"
		route:    "product"
		request: ["action", "correlationId", "name", "path", "repositoryRef", "root", "sourceRefs", "trackerAdapterRef", "trackerRef"]
		requireRequest: ["action"]
		response: ["chosen", "exitCode", "openQuestionRefs", "passed", "reason", "resultRefs", "results", "status", "summary", "trackers"]
		requireResponse: ["status", "summary"]
	}
	"close-item": {
		contract: "eaab581f91cee2108221f402d538cd5082c356dfdead94d781a75c685db0d654"
		route:    "tracker"
		request: ["closeReason", "correlationId", "id", "keepOpen", "moleculeRef", "restoreCopyReason", "root", "sourceRefs", "tracker", "trackerRef", "workRef"]
		requireRequest: ["id"]
		response: ["blockedBy", "closedIds", "exitCode", "item", "openQuestionRefs", "reason", "resultRefs", "status", "summary", "tracker"]
		requireResponse: ["status", "summary"]
	}
	"commit-formula": {
		contract: "44f783e99a4abbf609b31b6efbcbfb15aed86d070192b864065f2cbaf14ed32c"
		route:    "product"
		request: ["correlationId", "formulaRef", "path", "root", "sourceRefs"]
		requireRequest: []
		response: ["command", "exitCode", "openQuestionRefs", "resultRefs", "status", "summary"]
		requireResponse: ["status", "summary"]
	}
	"compare-what-was-read": {
		contract: "7cb786bb784e0002c3fa1abbd1d5fe912c34440266ff2e20c70aa941714f78ab"
		route:    "product"
		request: ["correlationId", "etags", "moleculeRef", "root", "sourceRefs", "tracker", "workRef"]
		requireRequest: ["etags"]
		response: ["changed", "exitCode", "openQuestionRefs", "reason", "resultRefs", "status", "summary"]
		requireResponse: ["status", "summary"]
	}
	"create-item": {
		contract: "a4b0fb137f18e68149acd825365b384259eba31c6833fa24051106bfeec25f0c"
		route:    "tracker"
		request: ["allocationNativeId", "allocationToken", "calls", "claim", "correlationId", "description", "id", "parent", "priority", "publicationPending", "replaceRecordedOnly", "replacedNativeIds", "replacesDeletedIds", "resumeAllocation", "root", "run", "sourceRefs", "step", "title", "tracker", "trackerRef", "values", "verifyUsing", "within", "workRef"]
		requireRequest: ["title"]
		response: ["allocationPending", "exitCode", "item", "madeId", "nativeId", "openQuestionRefs", "reason", "resultRefs", "status", "summary", "tracker"]
		requireResponse: ["status", "summary"]
	}
	"declare-conventions": {
		contract: "8cf074670628820c1cd2d892ba3319714638f82095e784118a518157850a2b00"
		route:    "product"
		request: ["announce", "conventionsRef", "correlationId", "root", "sourceRefs"]
		requireRequest: ["root"]
		response: ["changed", "declared", "exitCode", "openQuestionRefs", "renamed", "resultRefs", "status", "summary"]
		requireResponse: ["status", "summary"]
	}
	"describe-and-check": {
		contract: "f426615577bdbc72bd10e702c5aa37cf450436e9c9fe625ece7b89d09952c0f9"
		route:    "product"
		request: ["correlationId", "formulaRef", "mode", "root", "sourceRefs", "tracker"]
		requireRequest: ["root"]
		response: ["exitCode", "formulaCount", "openQuestionRefs", "problems", "resultRefs", "status", "summary", "undeclared"]
		requireResponse: ["status", "summary"]
	}
	"describe-provider": {
		contract: "bd21ab461fa0172eb86639447b30791c057c7b45c0d394c5a789c360db5fc05a"
		route:    "product"
		request: ["correlationId", "formulaManagementProviderRef", "formulaRef", "location", "module", "name", "sourceRefs"]
		requireRequest: []
		response: ["answers", "exitCode", "openQuestionRefs", "provider", "reason", "resultRefs", "status", "summary"]
		requireResponse: ["status", "summary"]
	}
	"describe-tracker": {
		contract: "27108250922fee43ec0e8188e8c85ac278ec719d9e5f7b45cc885ae6ac47f016"
		route:    "tracker"
		request: ["correlationId", "root", "sourceRefs", "tracker", "trackerAdapterRef"]
		requireRequest: []
		response: ["actor", "exitCode", "info", "openQuestionRefs", "path", "reason", "resultRefs", "status", "storeId", "summary", "tracker"]
		requireResponse: ["status", "summary"]
	}
	"find-a-held-procedure": {
		contract: "41d723eac5c434fd8bffd320df4787bb9f20d66747e7e5b3a58d87c9ab2b9d73"
		route:    "product"
		request: ["ask", "correlationId", "formulaRef", "ident", "json", "root", "sourceRefs"]
		requireRequest: ["ask", "root"]
		response: ["exitCode", "formula", "formulaCount", "formulaRef", "formulas", "openQuestionRefs", "path", "reason", "resultRefs", "status", "summary", "text"]
		requireResponse: ["status", "summary"]
	}
	"forward-to-the-tracker": {
		contract: "6f511eb9d30237e6b06a47e93d9f1890cd90b5ebb81ec928ba674c002e9d91a9"
		route:    "product"
		request: ["arguments", "correlationId", "etags", "root", "sourceRefs", "terminal", "tracker", "trackerCommandRef"]
		requireRequest: []
		response: ["answers", "closedRefs", "exitCode", "items", "openQuestionRefs", "operation", "output", "printed", "reason", "resultRefs", "status", "summary", "tracker"]
		requireResponse: ["status", "summary"]
	}
	"get-message": {
		contract: "e460903abdae6a8dbc646af16ac5edf79a1a375f0b4d11c2a76b2259b167ca89"
		route:    "product"
		request: ["correlationId", "id", "json", "messageId", "root", "sourceRefs", "taskMessageRef", "tracker", "workRef"]
		requireRequest: ["id", "messageId"]
		response: ["exitCode", "message", "openQuestionRefs", "reason", "resultRefs", "status", "summary"]
		requireResponse: ["status", "summary"]
	}
	"index-the-project": {
		contract: "482dff95466d6c24ee49658a85f631cf133d3e970721917449131a6dc2b0afde"
		route:    "product"
		request: ["background", "correlationId", "formulaRef", "root", "sourceRefs"]
		requireRequest: ["root"]
		response: ["exitCode", "fileCount", "formulaCount", "openQuestionRefs", "providersLeftOut", "resultRefs", "status", "summary", "unparsed"]
		requireResponse: ["status", "summary"]
	}
	"learn-the-conventions": {
		contract: "10db6359ebb61d63e5ef85dc483cbe7e968c2c9a6144bd589f547cca1b168899"
		route:    "product"
		request: ["correlationId", "sourceRefs"]
		requireRequest: []
		response: ["exitCode", "openQuestionRefs", "resultRefs", "status", "summary", "text"]
		requireResponse: ["status", "summary"]
	}
	"list-formulas": {
		contract: "5780d866e0461f07243b609ad1e324e4580a9141ffbb566e1fbbe37c1fef7a2e"
		route:    "product"
		request: ["correlationId", "formulaRef", "json", "root", "sourceRefs"]
		requireRequest: ["root"]
		response: ["exitCode", "formulaCount", "formulas", "openQuestionRefs", "resultRefs", "status", "summary"]
		requireResponse: ["status", "summary"]
	}
	"list-items": {
		contract: "2212cc697fb5507567750220411a9d1c87e258ea860ea0259a1308f65c233b49"
		route:    "tracker"
		request: ["correlationId", "limit", "migrationInventory", "parent", "root", "run", "scope", "sourceGoneIds", "sourceRefs", "tracker", "trackerRef", "workRef"]
		requireRequest: []
		response: ["choiceContext", "eligibleIds", "exitCode", "items", "omittedPublishedStepIds", "openQuestionRefs", "pickEvidenceRevisions", "publishedStepIds", "reason", "resultRefs", "runRoot", "status", "summary", "tracker"]
		requireResponse: ["status", "summary"]
	}
	"list-messages": {
		contract: "d32e49ac47036c786b912dd30357f5da1da7ed48f28a5b8d008718e3b2915660"
		route:    "product"
		request: ["correlationId", "cursor", "id", "json", "limit", "root", "sourceRefs", "taskMessageRef", "tracker", "workRef"]
		requireRequest: ["id"]
		response: ["exitCode", "messages", "nextCursor", "openQuestionRefs", "reason", "resultRefs", "status", "summary"]
		requireResponse: ["status", "summary"]
	}
	"list-provider-formulas": {
		contract: "f1f69a196f999de22dce2618d32e4d5b1e4a6ccd6be3dade174f85b69f88bac8"
		route:    "product"
		request: ["correlationId", "formulaManagementProviderRef", "formulaRef", "name", "sourceRefs"]
		requireRequest: ["name"]
		response: ["exitCode", "formulas", "openQuestionRefs", "reason", "resultRefs", "status", "summary"]
		requireResponse: ["status", "summary"]
	}
	"list-trackers": {
		contract: "1eebc31331c4d2024c992d4d13c0345bbce75a3bfb4ec0e3a75cc6136c14fc43"
		route:    "product"
		request: ["correlationId", "root", "sourceRefs", "trackerAdapterRef"]
		requireRequest: []
		response: ["chosen", "exitCode", "openQuestionRefs", "resultRefs", "status", "summary", "trackers"]
		requireResponse: ["status", "summary"]
	}
	"mark-messages-read": {
		contract: "701d9903746650fab70a19e162025631eaa28de6c36669bc794488d8eb792c86"
		route:    "product"
		request: ["author", "correlationId", "cursor", "id", "json", "limit", "messageReadMarkerRef", "root", "sourceRefs", "taskMessageRef", "tracker", "tree", "workRef"]
		requireRequest: []
		response: ["exitCode", "markedCount", "messages", "nextCursor", "openQuestionRefs", "reason", "resultRefs", "status", "summary"]
		requireResponse: ["status", "summary"]
	}
	"match-formulas": {
		contract: "47496cb01b26f233548e0f03e72ce4094147340921b2b1d05ace9410a25ac314"
		route:    "product"
		request: ["correlationId", "description", "exclude", "formulaRef", "root", "sourceRefs", "surface", "title", "workRef"]
		requireRequest: ["root", "title"]
		response: ["exitCode", "openQuestionRefs", "pourRef", "resultRefs", "status", "summary", "surfaced"]
		requireResponse: ["status", "summary"]
	}
	"migrate-workspace": {
		contract: "712c6de641d606faf26069df26db1487c1decefbf59888ff25eb46dfd5fefa1c"
		route:    "product"
		request: ["correlationId", "deletedIds", "fromStore", "fromTracker", "root", "sourceGoneIds", "sourceRefs", "toStore", "toTracker", "trackerRef", "workRef"]
		requireRequest: ["fromTracker", "root", "toTracker"]
		response: ["assigneesLeft", "exitCode", "mapped", "mappingPath", "moved", "openQuestionRefs", "reason", "resultRefs", "resumed", "status", "summary"]
		requireResponse: ["status", "summary"]
	}
	"move-a-workspace": {
		contract: "e8e3eebe7ef893408c90b710fa92a0a1f4f45c52894cc1654839c3757880e596"
		route:    "product"
		request: ["correlationId", "deletedIds", "fromStore", "fromTracker", "root", "sourceGoneIds", "sourceRefs", "toStore", "toTracker", "trackerRef", "workRef"]
		requireRequest: ["fromTracker", "toTracker"]
		response: ["assigneesLeft", "exitCode", "mapped", "mappingPath", "moved", "openQuestionRefs", "reason", "resultRefs", "resumed", "status", "summary"]
		requireResponse: ["status", "summary"]
	}
	"name-the-work": {
		contract: "346fe4498e32b65e2e7c090a5238b890c8bb3a79970d2a17c33a9379b1a595c9"
		route:    "product"
		request: ["correlationId", "description", "etags", "json", "parent", "priority", "root", "sourceRefs", "title", "tracker", "workRef"]
		requireRequest: ["root", "title"]
		response: ["exitCode", "item", "openQuestionRefs", "reason", "resultRefs", "status", "summary", "tracker", "workRef"]
		requireResponse: ["status", "summary"]
	}
	"notice-handmade-procedures": {
		contract: "be6c73e9710bf6a558b0c20dd84525efbef7bc8a99efbf1e0e8b8cf87bdb85c0"
		route:    "product"
		request: ["correlationId", "formulaRef", "root", "sourceRefs", "tracker"]
		requireRequest: ["root"]
		response: ["exitCode", "openQuestionRefs", "resultRefs", "status", "summary", "undeclared"]
		requireResponse: ["status", "summary"]
	}
	"nudge-towards-a-formula": {
		contract: "dbaf6705836ff395be96328563c39e7d92b5f888a72ade534a3af7e428087835"
		route:    "product"
		request: ["correlationId", "formulaRef", "root", "sourceRefs", "text"]
		requireRequest: ["text"]
		response: ["command", "exitCode", "nudged", "openQuestionRefs", "resultRefs", "status", "summary"]
		requireResponse: ["status", "summary"]
	}
	"open-tracker": {
		contract: "dd717ecc2bdb04d8a2b8019756252df4115e6d20da74378f0c4b36719b564dcd"
		route:    "tracker"
		request: ["correlationId", "prefix", "root", "sourceRefs", "tracker", "trackerAdapterRef", "trackerRef"]
		requireRequest: []
		response: ["created", "exitCode", "openQuestionRefs", "path", "reason", "resultRefs", "status", "summary", "tracker"]
		requireResponse: ["status", "summary"]
	}
	"pour-procedure": {
		contract: "623812352dff5f585ecfdc2b16d5910cd79380254a9aaa3f4bc56ae8b888c809"
		route:    "product"
		request: ["correlationId", "formulaRef", "ident", "json", "moleculeRef", "root", "sourceRefs", "tracker", "workRef"]
		requireRequest: ["ident", "root"]
		response: ["calls", "choice", "claims", "exitCode", "formulaRef", "guardRef", "lastKnownAllocations", "moleculeRef", "openQuestionRefs", "pickRefs", "reason", "resultRefs", "status", "stepRefs", "stepRefsByKey", "summary", "tracker", "verifyUsing"]
		requireResponse: ["status", "summary"]
	}
	"pour-steps": {
		contract: "5c7e05946a80bb7bfacbe6f047ca7275f0d6a8fe751becebca6ffcf606bb7808"
		route:    "tracker"
		request: ["choice", "correlationId", "description", "formulaRef", "moleculeRef", "root", "sourceRefs", "steps", "title", "tracker", "trackerRef", "verifyUsing"]
		requireRequest: ["formulaRef", "steps", "title"]
		response: ["exitCode", "guardId", "lastKnownAllocations", "openQuestionRefs", "reason", "resultRefs", "rootId", "status", "stepIds", "stepIdsByKey", "summary", "tracker"]
		requireResponse: ["status", "summary"]
	}
	"read-item-messages": {
		contract: "95cdb8e985623180a38001b275bb1fa982361b02cb6cbadf9e538dff763f9bf8"
		route:    "tracker"
		request: ["correlationId", "id", "messageId", "root", "sourceRefs", "taskMessageRef", "tracker", "workRef"]
		requireRequest: ["id"]
		response: ["allocationIdentity", "exitCode", "messages", "openQuestionRefs", "reason", "resultRefs", "status", "summary", "threadId", "tracker"]
		requireResponse: ["status", "summary"]
	}
	"read-new-messages": {
		contract: "521127fc7c9c6061453df8dd0347aef889fa5514fbff29f41706c4b654cc5cff"
		route:    "product"
		request: ["author", "correlationId", "cursor", "id", "json", "limit", "messageReadMarkerRef", "root", "sourceRefs", "taskMessageRef", "tracker", "tree", "workRef"]
		requireRequest: []
		response: ["exitCode", "messages", "nextCursor", "openQuestionRefs", "reader", "reason", "resultRefs", "status", "summary"]
		requireResponse: ["status", "summary"]
	}
	"read-run": {
		contract: "0fbb8d725e08215e4ecab06fcee8a28ee0b1a5a29097ffcbba8ec88fbbe77860"
		route:    "product"
		request: ["correlationId", "id", "moleculeRef", "root", "sourceRefs", "tracker", "workRef"]
		requireRequest: ["id"]
		response: ["exitCode", "openQuestionRefs", "reason", "resultRefs", "run", "status", "summary"]
		requireResponse: ["status", "summary"]
	}
	"ready-items": {
		contract: "477de89b1323c18622f21b3e2cd33f166a6c3a70b2d454bfdf3c2c5878a651e0"
		route:    "tracker"
		request: ["correlationId", "root", "sourceRefs", "tracker", "trackerRef", "workRef"]
		requireRequest: []
		response: ["exitCode", "items", "nativeIds", "openQuestionRefs", "reason", "resultRefs", "status", "summary", "tracker"]
		requireResponse: ["status", "summary"]
	}
	"record-choice": {
		contract: "81db421f3b711c4700566c7784641ce7834395a6b6efcc1d23cec9ad79654642"
		route:    "tracker"
		request: ["basis", "correlationId", "id", "outcome", "reopen", "root", "sourceRefs", "tracker", "trackerRef", "workRef"]
		requireRequest: ["basis", "id"]
		response: ["exitCode", "item", "openQuestionRefs", "reason", "resultRefs", "status", "summary", "tracker"]
		requireResponse: ["status", "summary"]
	}
	"record-claim": {
		contract: "f977b8ae55b893bdac3ace13e8a94361997e915f5a415a18e47bc63ff4c67f80"
		route:    "product"
		request: ["correlationId", "etags", "id", "root", "sourceRefs", "tracker", "values", "workRef"]
		requireRequest: ["id", "values"]
		response: ["exitCode", "item", "openQuestionRefs", "reason", "resultRefs", "status", "summary"]
		requireResponse: ["status", "summary"]
	}
	"record-pick": {
		contract: "0789078cd46525c0da6683f856c2ee15c1086b7f12807abda3e233050eb82c45"
		route:    "tracker"
		request: ["basis", "correlationId", "evidence", "evidenceVersion", "id", "moleculeRef", "observedAt", "result", "root", "sourceRefs", "tracker", "trackerRef", "workRef"]
		requireRequest: ["basis", "id", "result"]
		response: ["exitCode", "item", "openQuestionRefs", "reason", "resultRefs", "status", "summary", "tracker"]
		requireResponse: ["status", "summary"]
	}
	"record-the-choice": {
		contract: "96e695109ee98e17d658b2beca3fd0dec71af3d6b90ec024e3904acbd9304c11"
		route:    "product"
		request: ["basis", "correlationId", "id", "json", "outcome", "reopen", "root", "sourceRefs", "tracker", "workRef"]
		requireRequest: ["id"]
		response: ["exitCode", "openQuestionRefs", "reason", "resultRefs", "run", "status", "summary"]
		requireResponse: ["status", "summary"]
	}
	"record-the-pick": {
		contract: "3eed362563678b9fd37f2176bd684585a61de7023918c6bb400fcfe44013a2c9"
		route:    "product"
		request: ["basis", "correlationId", "evidence", "evidenceVersion", "id", "json", "observedAt", "result", "root", "sourceRefs", "tracker", "workRef"]
		requireRequest: ["id"]
		response: ["exitCode", "openQuestionRefs", "pick", "reason", "resultRefs", "run", "status", "summary"]
		requireResponse: ["status", "summary"]
	}
	"record-values": {
		contract: "8135cb44e696e0ace3d5e4bad041522010b64ed97a95de20906709c068e18d57"
		route:    "tracker"
		request: ["correlationId", "id", "requireOpen", "root", "sourceRefs", "tracker", "trackerRef", "values", "workRef"]
		requireRequest: ["id", "values"]
		response: ["exitCode", "item", "openQuestionRefs", "reason", "resultRefs", "status", "summary", "tracker"]
		requireResponse: ["status", "summary"]
	}
	"record-what-a-step-found": {
		contract: "13af8e86f05fab2b8dc0a188fb07bfad9c876ba131a4289b19bbd8edd8055b7f"
		route:    "product"
		request: ["correlationId", "etags", "id", "json", "root", "sourceRefs", "tracker", "values", "workRef"]
		requireRequest: ["id"]
		response: ["exitCode", "openQuestionRefs", "reason", "resultRefs", "run", "status", "summary"]
		requireResponse: ["status", "summary"]
	}
	"register-provider": {
		contract: "4936d2420b7c13bc80f70d7e361587e97021e2af1cd2a47c73c95724ceffc4c3"
		route:    "product"
		request: ["correlationId", "formulaManagementProviderRef", "formulaRef", "location", "module", "name", "root", "sourceRefs"]
		requireRequest: ["module", "name"]
		response: ["clashing", "exitCode", "openQuestionRefs", "provider", "reason", "resultRefs", "status", "summary"]
		requireResponse: ["status", "summary"]
	}
	"remove-provider": {
		contract: "e5bef61f7c0662e8f393738acd2b0268fbc7ca57f2c107943cc376a95904d417"
		route:    "product"
		request: ["correlationId", "formulaManagementProviderRef", "name", "sourceRefs"]
		requireRequest: ["name"]
		response: ["exitCode", "openQuestionRefs", "provider", "reason", "resultRefs", "status", "summary"]
		requireResponse: ["status", "summary"]
	}
	"report-what-is-yours-to-commit": {
		contract: "08c31c57f2c2f468bf94108e57025530a23daa3014948977f3b424af414ac56e"
		route:    "product"
		request: ["correlationId", "paths", "repositoryRef", "root", "sourceRefs"]
		requireRequest: ["root"]
		response: ["exitCode", "openQuestionRefs", "resultRefs", "status", "summary", "yours"]
		requireResponse: ["status", "summary"]
	}
	"resolve-formula": {
		contract: "d8159f05defccc0d3d00f5a868546cf38abfc20527552f3e44b6a261c4ab96ea"
		route:    "product"
		request: ["correlationId", "formulaRef", "ident", "root", "sourceRefs"]
		requireRequest: ["ident", "root"]
		response: ["exitCode", "formula", "formulaRef", "openQuestionRefs", "path", "reason", "resultRefs", "status", "summary"]
		requireResponse: ["status", "summary"]
	}
	"run-a-tracker-command": {
		contract: "4d82404458ac120f4dfea3ecb67c318ef86162086320616f84061e9531b87505"
		route:    "product"
		request: ["arguments", "correlationId", "etags", "root", "sourceRefs", "terminal", "tracker", "trackerCommandRef"]
		requireRequest: ["root"]
		response: ["closedRefs", "exitCode", "items", "openQuestionRefs", "output", "reason", "resultRefs", "status", "summary"]
		requireResponse: ["status", "summary"]
	}
	"ship-a-tracker": {
		contract: "ab3207384176f8997107e6931b4a59d3c8d4ac048499a368dcb21b7edc469fba"
		route:    "product"
		request: ["correlationId", "directory", "name", "sourceRefs", "trackerAdapterRef"]
		requireRequest: ["name"]
		response: ["exitCode", "openQuestionRefs", "path", "reason", "resultRefs", "status", "summary"]
		requireResponse: ["status", "summary"]
	}
	"show-formula": {
		contract: "5bda28595fab9a27b81160f1cdd19c9d45c168d885748e29271dbc30419f4b2e"
		route:    "product"
		request: ["correlationId", "formulaRef", "ident", "root", "sourceRefs"]
		requireRequest: ["ident", "root"]
		response: ["exitCode", "openQuestionRefs", "path", "reason", "resultRefs", "status", "summary", "text"]
		requireResponse: ["status", "summary"]
	}
	"show-item": {
		contract: "09024c2b5e2c5dc4fa829904027919312192439ad3d755fd7bbb27dad187021e"
		route:    "tracker"
		request: ["allocationNativeId", "allocationToken", "correlationId", "id", "readRelationshipIds", "root", "sourceGoneIds", "sourceRefs", "tracker", "trackerRef", "workRef"]
		requireRequest: ["id"]
		response: ["allocationToken", "children", "exitCode", "item", "nativeId", "nativeNeedIds", "nativeParentId", "nativeRunId", "openQuestionRefs", "outsideRelationshipIds", "reason", "resultRefs", "status", "summary", "tracker"]
		requireResponse: ["status", "summary"]
	}
	"show-provider-formula": {
		contract: "0180835e4bd2add9aecdb02e40706f4c60cef6c07e45c183ea2c41713d78aee4"
		route:    "product"
		request: ["correlationId", "formulaManagementProviderRef", "formulaRef", "ident", "name", "root", "sourceRefs"]
		requireRequest: ["ident", "name"]
		response: ["exitCode", "formula", "formulaRef", "openQuestionRefs", "reason", "resultRefs", "status", "summary"]
		requireResponse: ["status", "summary"]
	}
	"start-named-work": {
		contract: "8a32a093ba62f6015e310933e693952ccb22807bb5027073525b651fbdd79711"
		route:    "product"
		request: ["correlationId", "description", "etags", "formulaRef", "json", "moleculeRef", "parent", "priority", "quiet", "root", "sourceRefs", "title", "tracker", "workRef"]
		requireRequest: ["root", "title"]
		response: ["exitCode", "item", "openQuestionRefs", "reason", "resultRefs", "status", "summary", "surfaced", "workRef"]
		requireResponse: ["status", "summary"]
	}
	"teach-the-conventions": {
		contract: "899924b806937e5dda1caf59b3abd5a9708fc39e01b0952d5b8ba5bd41c8a1e2"
		route:    "product"
		request: ["correlationId", "sourceRefs"]
		requireRequest: []
		response: ["exitCode", "openQuestionRefs", "resultRefs", "status", "summary", "text"]
		requireResponse: ["status", "summary"]
	}
	"turn-metrics-off": {
		contract: "fd1473decf3dbe1a603a097a9985aba4d42ebe721a8bbf9c1f91dc84645e49ef"
		route:    "product"
		request: ["correlationId", "repositoryRef", "root", "sourceRefs", "tracker"]
		requireRequest: []
		response: ["exitCode", "openQuestionRefs", "path", "resultRefs", "status", "summary", "turnedOff"]
		requireResponse: ["status", "summary"]
	}
	"undo-earlier-adoption": {
		contract: "524d614ee9960e142343091e2fb2436f08440ecf75b41b9cd7043c697f0a93df"
		route:    "product"
		request: ["apply", "correlationId", "repositoryRef", "root", "sourceRefs", "tracker"]
		requireRequest: ["root"]
		response: ["adopted", "command", "exitCode", "hooksReplaced", "openQuestionRefs", "pending", "resultRefs", "status", "summary", "tracker", "undone", "workspace"]
		requireResponse: ["status", "summary"]
	}
	"update-item": {
		contract: "1e1538541937ec752e0415024ebd0bc756418a1302a453f953e790b073f4827f"
		route:    "tracker"
		request: ["assignee", "correlationId", "dropNeeds", "dropParent", "id", "parent", "priority", "reconfirmDeletedIds", "root", "sourceRefs", "status", "title", "tracker", "trackerRef", "workRef"]
		requireRequest: ["id"]
		response: ["confirmedDeletedIds", "exitCode", "item", "openQuestionRefs", "reason", "resultRefs", "status", "summary", "tracker"]
		requireResponse: ["status", "summary"]
	}
	"use-tracker": {
		contract: "8a67bc9c0db3c739628fc9d07004c58fe9f7fbd60b9e6037f5f8587e9c9bb49c"
		route:    "product"
		request: ["correlationId", "name", "repositoryRef", "root", "sourceRefs", "trackerAdapterRef", "trackerRef"]
		requireRequest: ["name", "root"]
		response: ["actor", "exitCode", "name", "openQuestionRefs", "previous", "reason", "resultRefs", "status", "summary"]
		requireResponse: ["status", "summary"]
	}
	"write-a-procedure-down": {
		contract: "295386c4996e18e733a5337cf147e69aa05e23f77c9fe63761598199cdeff137"
		route:    "product"
		request: ["correlationId", "directory", "formulaRef", "fromRef", "path", "root", "sourceRefs", "text", "title", "tracker"]
		requireRequest: ["root"]
		response: ["command", "exitCode", "openQuestionRefs", "path", "problems", "resultRefs", "status", "summary"]
		requireResponse: ["status", "summary"]
	}
	"write-formula": {
		contract: "4d69a2553266691842ad37aadb34e84985e63023018738aa57726a519c83b96b"
		route:    "product"
		request: ["correlationId", "directory", "formulaRef", "fromRef", "root", "sourceRefs", "title", "tracker"]
		requireRequest: ["root", "title"]
		response: ["exitCode", "left", "openQuestionRefs", "path", "reason", "resultRefs", "seeded", "status", "stepsFrom", "summary"]
		requireResponse: ["status", "summary"]
	}
	"write-item-message": {
		contract: "952853c7119b6960cb63bce95d1571ce5a7bc9f4d84b939945c60b45699eba42"
		route:    "tracker"
		request: ["afterMessageId", "body", "correlationId", "id", "readBy", "root", "sourceRefs", "submissionId", "taskMessageRef", "tracker", "workRef"]
		requireRequest: ["body", "id", "submissionId"]
		response: ["exitCode", "message", "openQuestionRefs", "reason", "resultRefs", "status", "submissionId", "summary", "tracker"]
		requireResponse: ["status", "summary"]
	}
	"write-tracker": {
		contract: "f5d30c6ed90408ee87d51c0ddb2079dfa8fdbb6cdec7c9836690550aab79595c"
		route:    "product"
		request: ["correlationId", "directory", "name", "sourceRefs", "trackerAdapterRef"]
		requireRequest: ["name"]
		response: ["exitCode", "openQuestionRefs", "path", "reason", "resultRefs", "status", "summary"]
		requireResponse: ["status", "summary"]
	}
}
