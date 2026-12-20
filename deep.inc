// Extract only currently visible/player-owned information. No evaluation of arbitrary Lua.
static P singleton(S ns, S name) {
    P k = klass(ns, name);
    API(class_get_parent, P, P);
    for (P c = k; c; c = class_get_parent(c)) {
        for (S key : {"singleton", "Singleton", "SINGLETON", "_instance"}) {
            P value = property(nullptr, c, key);
            if (value && cls(value) == k)
                return value;
        }
    }
    return first(name, ns);
}

static std::vector<P> listEntries(P group, int maxCount) {
    if (!group)
        return {};
    API(class_get_name, S, P);
    API(array_length, uint32_t, P);
    API(array_object_header_size, uint32_t, void);
    S n = class_get_name(cls(group));
    std::vector<P> rows;
    if (!strcmp(n, "String[]")) {
        P *items = (P *)((char *)group + array_object_header_size());
        for (int i = 0; i < (int)array_length(group) && i < maxCount; i++)
            if (items[i])
                rows.push_back(items[i]);
        return rows;
    }
    if (!strcmp(n, "List`1")) {
        int count = value<int>(call(group, "get_Count"), "Int32");
        if (count <= 0 || count > 8192)
            return {};
        P get = methodWithArg(cls(group), "get_Item", klass("System", "Int32"));
        for (int i = count - 1; i >= 0 && (int)rows.size() < maxCount; --i) {
            P child = invoke(group, get, &i);
            if (child)
                rows.push_back(child);
        }
        return rows;
    }
    // Materialize a managed array through ICollection<T>.CopyTo, without inspecting its layout.
    if (!strcmp(n, "Dictionary`2"))
        group = call(group, "get_Values");
    API(class_get_methods, P, P, P *);
    API(method_get_param_count, uint32_t, P);
    API(method_get_param, P, P, uint32_t);
    API(method_get_name, S, P);
    API(class_from_type, P, P);
    API(class_get_element_class, P, P);
    API(class_is_valuetype, bool, P);
    API(array_new, P, P, uintptr_t);
    API(class_get_rank, int, P);
    API(runtime_invoke, P, P, P, P *, P *);
    P cursor = nullptr;
    while (P method = class_get_methods(cls(group), &cursor)) {
        auto arguments = method_get_param_count(method);
        if (strcmp(method_get_name(method), "CopyTo") || (arguments != 1 && arguments != 2))
            continue;
        if (arguments == 2 && class_from_type(method_get_param(method, 1)) != klass("System", "Int32"))
            continue;
        P arrayClass = class_from_type(method_get_param(method, 0));
        if (!arrayClass || class_get_rank(arrayClass) != 1)
            continue;
        P element = class_get_element_class(arrayClass);
        if (!element || class_is_valuetype(element))
            continue;
        int count = value<int>(call(group, "get_Count"), "Int32");
        if (count <= 0 || count > 8192)
            return {};
        P dest = require(array_new(element, count), "collection");
        if (arguments == 1)
            invoke(group, method, dest);
        else {
            int index = 0;
            P args[] = {dest, &index}, err = nullptr;
            runtime_invoke(method, group, args, &err);
            if (err)
                throw "collection copy";
        }
        P *items = (P *)((char *)dest + array_object_header_size());
        for (int i = (int)array_length(dest) - 1; i >= 0 && (int)rows.size() < maxCount; i--)
            if (items[i])
                rows.push_back(items[i]);
        break;
    }
    return rows;
}
static NSArray *asNames(P group, int limit) {
    NSMutableArray *names = [NSMutableArray array];
    for (P x : listEntries(group, limit)) {
        if (cls(x) == klass("System", "String"))
            [names addObject:str(x)];
        else if (cls(x) == klass("Sunshine.Metric", "InventoryItem"))
            [names addObject:str(call(x, "get_displayName"))];
    }
    return names;
}
static bool seenResponse(P item) {
    try {
        P response = call(item, "get_response");
        P dest = field(response, "destinationEntry");
        if (!dest || cls(dest) != klass("PixelCrushers.DialogueSystem", "DialogueEntry"))
            return false;
        P lua = klass("PixelCrushers.DialogueSystem", "DialogueLua");
        P status = invoke(nullptr, methodWithArg(lua, "GetSimStatus", cls(dest)), dest);
        NSString *marked = str(property(nullptr, lua, "WasDisplayed"));
        return [str(status) isEqual:@"WasDisplayed"] || (marked.length && [str(status) isEqual:marked]);
    } catch (S) {
        return false;
    }
}
static NSDictionary *sheetFacts() {
    // This read-only in-memory DTO reflects acquired items, NOT the global item catalogue.
    P sheet = call(nullptr, "Serialize", klass("", "CharacterSheetPersister"));
    API(class_get_name, S, P);
    API(class_get_declaring_type, P, P);
    if (!sheet || strcmp(class_get_name(cls(sheet)), "CharacterSheetState") ||
        class_get_declaring_type(cls(sheet)) != klass("", "CharacterSheetPersister"))
        return @{};
    NSMutableDictionary *data = [NSMutableDictionary dictionary];
    for (S k : {"gainedItems", "equippedItems", "fixedThoughts", "cookingThoughts"}) {
        try {
            P group = field(sheet, k);
            if (group)
                data[@(k)] = asNames(group, 64);
        } catch (S) {
        }
    }
    NSMutableDictionary *skills = [NSMutableDictionary dictionary];
    for (S k : {"intellect",
                "psyche",
                "fysique",
                "motorics",
                "logic",
                "encyclopedia",
                "rhetoric",
                "drama",
                "conceptualization",
                "visualCalculus",
                "volition",
                "inlandEmpire",
                "empathy",
                "authority",
                "suggestion",
                "espritDeCorps",
                "physicalInstrument",
                "electrochemistry",
                "endurance",
                "halfLight",
                "painThreshold",
                "shivers",
                "handEyeCoordination",
                "perception",
                "reaction",
                "savoirFaire",
                "interfacing",
                "composure"}) {
        try {
            P skill = field(sheet, k);
            if (skill)
                skills[@(k)] = @(value<int>(field(skill, "value"), "Int32"));
        } catch (S) {
        }
    }
    if (skills.count)
        data[@"skills"] = skills;
    return data;
}
// Only collect literal flag writes. Never evaluate scripts or fetch dialogue text.
static void flagWrites(P entry, NSMutableSet *writes) {
    if (!entry || cls(entry) != klass("PixelCrushers.DialogueSystem", "DialogueEntry"))
        return;
    NSString *source = str(field(entry, "userScript"));
    if (!source.length || source.length > 8192)
        return;
    static NSRegularExpression *assignment = [NSRegularExpression
        regularExpressionWithPattern:
            @"(?:^|[;\\n])\\s*(?:FinishTask\\s*\\(\\s*[\"']([a-zA-Z0-9_. -]{2,160})[\"']\\s*\\)|"
            @"SetVariableValue\\s*\\(\\s*[\"']([a-zA-Z0-9_. -]{2,160})[\"']\\s*,\\s*true\\s*\\)|"
            @"Variable\\s*\\[\\s*[\"']([a-zA-Z0-9_. -]{2,160})[\"']\\s*\\]\\s*=\\s*true\\b)"
                             options:0
                               error:nil];
    for (NSTextCheckingResult *m in
         [assignment matchesInString:source options:0 range:NSMakeRange(0, source.length)]) {
        for (NSUInteger i = 1; i < m.numberOfRanges; i++)
            if ([m rangeAtIndex:i].location != NSNotFound)
                [writes addObject:[source substringWithRange:[m rangeAtIndex:i]]];
    }
}
static NSSet *responseWrites(P item) {
    NSMutableSet *writes = [NSMutableSet set];
    try {
        flagWrites(field(call(item, "get_response"), "destinationEntry"), writes);
    } catch (S) {
    }
    return writes;
}
static NSSet *conversationWrites(P entity) {
    static NSMutableDictionary *cache = [NSMutableDictionary dictionary];
    P c = call(entity, "get_ConversationObject");
    if (!c || cls(c) != klass("PixelCrushers.DialogueSystem", "Conversation"))
        return nil;
    NSNumber *key = @(value<int>(field(c, "id"), "Int32"));
    if (cache[key])
        return cache[key];
    if (cache.count >= 256)
        [cache removeAllObjects];
    NSMutableSet *flags = [NSMutableSet set];
    for (P entry : listEntries(field(c, "dialogueEntries"), 2048))
        flagWrites(entry, flags);
    cache[key] = flags;
    return flags;
}
static void recordGoal(P item, NSString *title, NSMutableDictionary *links) {
    try {
        NSString *done = str(call(item, "get_DoneVariable"));
        if (done.length)
            links[done] = title;
    } catch (S) {
    }
}
static void connectGoals(NSMutableDictionary *state, std::map<int, P> &entities, NSDictionary *links) {
    for (NSString *key in @[ @"nearby", @"options" ]) {
        for (NSMutableDictionary *o in state[key]) {
            NSSet *flags = o[@"_flags"];
            [o removeObjectForKey:@"_flags"];
            try {
                auto it = entities.find([o[@"id"] intValue]);
                if (it != entities.end() &&
                    ([o[@"kind"] isEqual:@"person"] || [o[@"kind"] isEqual:@"object"])) {
                    flags = conversationWrites(it->second);
                }
                NSMutableSet *matches = [NSMutableSet set];
                for (NSString *flag in flags)
                    if (links[flag])
                        [matches addObject:links[flag]];
                if (matches.count)
                    o[@"goals"] = [matches.allObjects sortedArrayUsingSelector:@selector(compare:)];
            } catch (S) {
            }
        }
    }
}

static void deepFacts(NSMutableDictionary *state, NSMutableDictionary *links) {
    try {
        P app = singleton("FortressOccident", "ApplicationManager");
        if (app) {
            P scene = call(app, "get_CurrentSceneProperties");
            NSString *area = scene ? str(field(scene, "SceneId")) : nil;
            if (!area.length && scene)
                area = str(field(scene, "SceneName"));
            if (area.length)
                state[@"area"] = area;
        }
    } catch (S) {
    }
    try {
        P player = singleton("Sunshine.Metric", "PlayerCharacter");
        if (player) {
            state[@"level"] = @(value<int>(call(player, "get_Level"), "Int32"));
            state[@"skillPoints"] = @(value<int>(call(player, "get_SkillPoints"), "Int32"));
        }
    } catch (S) {
    }
    try {
        P clock = singleton("", "SunshineClock");
        if (clock)
            state[@"minute"] = @(value<int>(call(call(clock, "get_Time"), "get_Minutes"), "Int32"));
    } catch (S) {
    }
    try {
        P journal = property(nullptr, klass("Sunshine.Journal", "JournalModel"), "SINGLETON");
        if (journal) {
            NSMutableArray *active = [NSMutableArray array], *done = [NSMutableArray array];
            NSMutableArray *goals = [NSMutableArray array];
            for (P task : listEntries(field(journal, "GainedTasks"), 256)) {
                if (cls(task) != klass("Sunshine.Journal", "JournalTask") ||
                    !value<bool>(call(task, "get_IsVisible"), "Boolean") ||
                    value<bool>(call(task, "get_IsSecret"), "Boolean") ||
                    value<bool>(call(task, "get_IsCanceled"), "Boolean"))
                    continue;
                NSString *name = str(call(task, "get_LocalizedName"));
                if (!name.length)
                    continue;
                if (value<bool>(call(task, "get_IsDone"), "Boolean")) {
                    if (done.count < 5)
                        [done addObject:name];
                } else {
                    [active addObject:name];
                    NSMutableDictionary *goal = [@{@"title" : name} mutableCopy];
                    [goals addObject:goal];
                    recordGoal(task, name, links);
                    try {
                        goal[@"timed"] = @(value<bool>(call(task, "get_IsTimed"), "Boolean"));
                        goal[@"description"] = str(call(task, "get_LocalizedDescription"));
                        NSMutableArray *steps = [NSMutableArray array];
                        goal[@"steps"] = steps;
                        for (P item : listEntries(field(task, "GainedSubtasks"), 64)) {
                            if (cls(item) != klass("Sunshine.Journal", "JournalSubtask") ||
                                !value<bool>(call(item, "get_IsVisible"), "Boolean") ||
                                value<bool>(call(item, "get_IsDone"), "Boolean") ||
                                value<bool>(call(item, "get_IsCanceled"), "Boolean") ||
                                value<bool>(call(item, "get_IsSecret"), "Boolean"))
                                continue;
                            recordGoal(item, name, links);
                            NSString *step = str(call(item, "get_LocalizedName"));
                            if (step.length)
                                [steps addObject:step];
                        }
                    } catch (S) {
                    }
                }
            }
            state[@"tasks"] = active;
            state[@"journal"] = goals;
            state[@"completed"] = done;
        }
    } catch (S) {
    }
    static NSDictionary *previous = nil;
    static NSString *stamp = nil;
    static double checked = 0;
    NSString *key = [NSString stringWithFormat:@"%@/%@/%@/%@", state[@"loadEpoch"],
                                               state[@"conversation"], state[@"node"], state[@"area"]];
    double now = NSProcessInfo.processInfo.systemUptime;
    if (![stamp isEqual:key] || now - checked > 5) {
        previous = nil;
        try {
            previous = sheetFacts();
        } catch (S) {
        }
        stamp = key;
        checked = now;
    }
    if (previous)
        [state addEntriesFromDictionary:previous];
}

// Use the check already prepared for the tooltip. No roll, activation or RNG calls.
static NSDictionary *rollInfo(P item, bool red) {
    NSMutableDictionary *r = [@{@"type" : red ? @"red" : @"white"} mutableCopy];
    try {
        if (value<bool>(field(item, "fakeCheck"), "Boolean"))
            return @{@"type" : @"unknown"};
        P data = field(field(item, "checkHolderComponent"), "tooltipData");
        if (!data)
            data = call(field(item, "tooltipSourceComponent"), "get_Data");
        P result = field(data, "checkResult");
        if (!result || cls(result) != klass("Sunshine.Metric", "CheckResult"))
            return r;
        if (value<bool>(field(result, "isLocked"), "Boolean")) {
            r[@"locked"] = @YES;
            return r;
        }
        P forced = field(result, "forced");
        API(object_unbox, P, P);
        API(class_value_size, int, P, uint32_t *);
        uint32_t alignment = 0;
        if (cls(forced) != klass("Sunshine.Metric", "CheckForced") ||
            class_value_size(cls(forced), &alignment) != 4 ||
            *static_cast<int *>(object_unbox(forced)) != 0)
            return r;
        float p = value<float>(call(result, "Probability"), "Single");
        if (isfinite(p) && p > 0 && p < 1)
            r[@"pct"] = @(lround(p * 100));
        else if (isfinite(p) && p > 1 && p <= 100)
            r[@"pct"] = @(lround(p));
        NSString *skill = str(call(result, "SkillName"));
        if (skill.length && skill.length <= 40)
            r[@"skill"] = skill;
    } catch (S) {
    }
    return r;
}
