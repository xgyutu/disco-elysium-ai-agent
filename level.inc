// Upgrades are permitted only from an idle, controllable world snapshot.
static P playerSheet() {
    P sheet = nullptr;
    for (P obj : objects("Sunshine.Metric", "CharacterSheet")) {
        if (!obj || !value<bool>(call(obj, "get_IsPlayer"), "Boolean"))
            continue;
        if (sheet)
            throw "ambiguous player sheet";
        sheet = obj;
    }
    return require(sheet, "player sheet");
}
static bool eligible(P skill) {
    if (!skill || cls(skill) != klass("Sunshine.Metric", "Skill"))
        return false;
    P method = methodWithArg(klass("", "LevelingUtils"), "IsSkillUpgradeable", cls(skill));
    return value<bool>(invoke(nullptr, method, skill), "Boolean");
}
static void readUpgrades(NSMutableDictionary *s) {
    if (![s[@"autoSheet"] boolValue] || ![s[@"status"] isEqual:@"idle"] ||
        [s[@"skillPoints"] intValue] < 1)
        return;
    try {
        P sheet = playerSheet();
        NSMutableDictionary *choices = [NSMutableDictionary dictionary];
        for (NSString *name in s[@"skills"]) {
            P skill = field(sheet, name.UTF8String);
            if (eligible(skill)) {
                choices[name] = @(value<int>(field(skill, "rankValue"), "Int32"));
            }
        }
        s[@"upgrades"] = choices;
        NSMutableDictionary *names = [NSMutableDictionary dictionary];
        NSMutableArray *failed = [NSMutableArray array];
        API(object_unbox, P, P);
        P skillType = klass("Sunshine.Metric", "SkillType");
        P nameMethod = methodWithArg(klass("Sunshine.Metric", "Skill"),
                                     "SkillTypeToLocalizedNameToUpper", skillType);
        NSMutableDictionary *skillIDs = [NSMutableDictionary dictionary];
        for (NSString *key in choices) {
            P tag = field(field(sheet, key.UTF8String), "skillType");
            if (cls(tag) != skillType)
                continue;
            skillIDs[@(*static_cast<int *>(object_unbox(tag)))] = key;
            NSString *name = str(invoke(nullptr, nameMethod, object_unbox(tag)));
            if (name.length)
                names[key] = name;
        }
        s[@"skillNames"] = names;
        for (P check :
             listEntries(property(nullptr, klass("", "FailedWhiteChecks"), "WhiteCheckCache"), 128)) {
            if (cls(check) != klass("", "WhiteCheck") ||
                value<bool>(field(check, "isOnlySeen"), "Boolean"))
                continue;
            P tag = field(check, "SkillType");
            if (cls(tag) != skillType)
                continue;
            NSString *key = skillIDs[@(*static_cast<int *>(object_unbox(tag)))];
            if (key && ![failed containsObject:key])
                [failed addObject:key];
        }
        s[@"failedWhite"] = failed;

    } catch (S) {
    }
}
static bool levelSkill(NSString *name, NSDictionary *s) {
    if (![name isKindOfClass:NSString.class] || !s[@"upgrades"][name] || ![s[@"autoSheet"] boolValue] ||
        ![s[@"status"] isEqual:@"idle"])
        return false;
    P player = singleton("Sunshine.Metric", "PlayerCharacter");
    int points = value<int>(call(player, "get_SkillPoints"), "Int32");
    if (points < 1 || points != [s[@"skillPoints"] intValue])
        return false;
    P sheet = playerSheet(), skill = field(sheet, name.UTF8String);
    if (!eligible(skill) ||
        value<int>(field(skill, "rankValue"), "Int32") != [s[@"upgrades"][name] intValue])
        return false;
    P tag = field(skill, "skillType");
    API(object_unbox, P, P);
    API(class_get_method_from_name, P, P, S, int);
    API(class_from_type, P, P);
    API(method_get_param, P, P, uint32_t);
    API(runtime_invoke, P, P, P, P *, P *);
    P m = require(class_get_method_from_name(klass("", "LevelingUtils"), "UpgradeSkill", 2), "upgrade");
    if (class_from_type(method_get_param(m, 0)) != klass("Sunshine.Metric", "CharacterSheet") ||
        cls(tag) != klass("Sunshine.Metric", "SkillType") ||
        class_from_type(method_get_param(m, 1)) != cls(tag))
        return false;
    P args[] = {sheet, object_unbox(tag)}, err = nullptr;
    P result = runtime_invoke(m, nullptr, args, &err);
    return !err && value<bool>(result, "Boolean") &&
           value<int>(call(player, "get_SkillPoints"), "Int32") == points - 1 &&
           value<int>(field(skill, "rankValue"), "Int32") == [s[@"upgrades"][name] intValue] + 1;
}

static bool sheetOwned = false, sheetSeen = false;
static NSUInteger sheetEpoch;
static double sheetStart;
static bool inSheet() {
    P c = klass("Sunshine.Views", "ViewController");
    P v = call(nullptr, "GetCurrentView", c);
    return v && cls(v) == klass("Sunshine.Views", "CharacterSheetView");
}
static void toggleSheet() {
    API(runtime_invoke, P, P, P, P *, P *);
    API(class_get_method_from_name, P, P, S, int);
    P tag = property(nullptr, klass("Sunshine.Views", "ViewType"), "CHARACTERSHEET");
    API(object_unbox, P, P);
    bool force = false;
    P args[] = {object_unbox(require(tag, "charsheet")), &force}, err = nullptr;
    runtime_invoke(
        require(class_get_method_from_name(klass("Sunshine.Views", "ViewController"), "ToggleView", 2),
                "toggle"),
        nullptr, args, &err);
    if (err)
        throw "toggle failed";
}
