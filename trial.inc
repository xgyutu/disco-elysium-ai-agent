// Compiled into the bridge. These controls never exist in a regular play session.
static NSString *testSaves;
static NSString *canonical(NSString *p) {
    return p.stringByStandardizingPath.stringByResolvingSymlinksInPath;
}
static bool denied(S pathName) {
    S p = getenv(pathName);
    if (!p)
        return false;
    struct stat st;
    return stat(p, &st) != 0 && (errno == EPERM || errno == EACCES);
}
static NSString *verifyTrial() {
    if (!denied("DE_ORIGINAL") || !denied("DE_STEAM"))
        throw "sandbox";
    NSString *expected = canonical(testSaves);
    NSString *actual =
        str(call(nullptr, "GetSaveGameDirectoryPath", klass("", "SunshinePersistenceFileManager")));
    if (!actual.length || ![canonical(actual) isEqual:expected])
        throw "SaveGames mismatch";
    NSString *data = str(call(nullptr, "get_persistentDataPath", klass("UnityEngine", "Application")));
    if (![canonical(data) isEqual:expected.stringByDeletingLastPathComponent])
        throw "persistentDataPath mismatch";
    return expected;
}
static P first(S name, S ns = "") {
    auto list = objects(ns, name);
    return list.size() == 1 ? list.front() : nullptr;
}
static void openArchetypes() {
    API(class_get_field_from_name, P, P, S);
    API(field_static_get_value, void, P, P);
    API(class_get_method_from_name, P, P, S, int);
    API(runtime_invoke, P, P, P, P *, P *);
    P type = klass("Sunshine.Views", "ViewType");
    int view = -1;
    field_static_get_value(require(class_get_field_from_name(type, "ARCHETYPE_SELECTION"), "view type"),
                           &view);
    if (view < 0)
        throw "invalid view type";
    bool force = false;
    P argv[] = {&view, &force};
    P err = nullptr;
    P method =
        require(class_get_method_from_name(klass("Sunshine.Views", "ViewController"), "ToggleView", 2),
                "ToggleView");
    runtime_invoke(method, nullptr, argv, &err);
    if (err)
        throw "ToggleView";
}
static NSString *confirmation() {
    for (P c : objects("", "ConfirmationController"))
        if (value<bool>(call(c, "get_IsVisible"), "Boolean")) {
            P t = field(c, "Text");
            return t ? str(call(t, "get_text")) : @"unknown";
        }
    return @"";
}
static bool objectShown(P transform) {
    return transform &&
           value<bool>(call(call(transform, "get_gameObject"), "get_activeInHierarchy"), "Boolean");
}
static bool waitingForIntroClick() {
    P switcher = first("RedButtonSwitch");
    return switcher && value<bool>(call(switcher, "IsAnyFakeButtonActive"), "Boolean") &&
           objectShown(field(switcher, "FakeButton")) &&
           !objectShown(field(switcher, "LedgerFakeButton"));
}
static NSDictionary *inspectIntro() {
    API(class_get_field_from_name, P, P, S);
    API(field_static_get_value, void, P, P);
    API(field_get_flags, int, P);
    API(field_get_type, P, P);
    API(class_from_type, P, P);
    P whirling = klass("", "WhirlingNewGameManager");
    NSMutableDictionary *flags = [NSMutableDictionary dictionary];
    for (S name : {"IsIntroInProgress", "IsIntroRunning", "isComatose", "IsActivityStarting"}) {
        P f = class_get_field_from_name(whirling, name);
        if (!f || !(field_get_flags(f) & 0x10) ||
            class_from_type(field_get_type(f)) != klass("System", "Boolean"))
            continue;
        bool v = false;
        field_static_get_value(f, &v);
        flags[@(name)] = @(v);
    }
    flags[@"introClick"] = @(waitingForIntroClick());
    flags[@"focused"] = @(NSApp.active);
    NSMutableArray *ui = [NSMutableArray array];
    for (P b : objects("UnityEngine.UI", "Button")) {
        if (value<bool>(call(b, "get_isActiveAndEnabled"), "Boolean") &&
            value<bool>(call(b, "IsInteractable"), "Boolean"))
            [ui addObject:str(call(b, "get_name"))];
        if (ui.count >= 24)
            break;
    }
    flags[@"buttons"] = ui;
    return flags;
}
static NSDictionary *trialState() {
    P persistence = klass("", "SunshinePersistence");
    bool lobby = false, saving = false;
    try {
        lobby = value<bool>(call(nullptr, "IsInLobby", persistence), "Boolean");
        saving = value<bool>(call(nullptr, "CanSave", persistence), "Boolean");
    } catch (S why) {
        return @{@"status" : @"initializing", @"pending" : @(why)};
    }
    API(class_get_name, S, P);
    P current = call(nullptr, "GetCurrentView", klass("Sunshine.Views", "ViewController"));
    NSString *view = current ? @(class_get_name(cls(current))) : @"";
    P world = first("World");
    bool running = world && value<bool>(call(world, "get_isRunning"), "Boolean");
    P selector = first("FourArchetypeSelector");
    NSMutableArray *types = [NSMutableArray array];
    if (selector) {
        for (P a : objects("", "ArchetypeSelectButton")) {
            if (!value<bool>(field(a, "IsCustomCharacterButton"), "Boolean"))
                [types addObject:@(value<int>(field(a, "selectionIndex"), "Int32"))];
        }
    }
    NSMutableArray *menuButtons = [NSMutableArray array];
    if ([view isEqual:@"MainMenuView"]) {
        for (P btn : objects("", "MainMenuButton")) {
            P label = field(btn, "text");
            if (label)
                [menuButtons addObject:str(call(label, "get_text"))];
        }
    }
    NSDictionary *intro = (running && [view isEqual:@"SpecialView"]) ? inspectIntro() : @{};
    return @{
        @"intro" : intro,
        @"confirm" : confirmation(),
        @"menuEntries" : menuButtons,
        @"tutorial" : @(first("ConventionTutorialScreenFiddler") != nullptr),
        @"canMove" : @NO,
        @"nearby" : @[],
        @"lobby" : @(lobby),
        @"view" : view,
        @"running" : @(running),
        @"inMenu" : @(value<bool>(call(nullptr, "IsInMenu", persistence), "Boolean")),
        @"menu" : @(first("MainMenuList") != nullptr),
        @"canSave" : @(saving),
        @"persistence" : @(first("SunshinePersistence") != nullptr),
        @"archetypes" : [types sortedArrayUsingSelector:@selector(compare:)],
        @"selected" : @(selector && field(selector, "selectedArchetypeButton") != nullptr),
        @"loading" : @(value<bool>(call(nullptr, "get_IsLoadingLevel", klass("", "World")), "Boolean"))
    };
}
static void testControl(NSString *action, NSDictionary *now) {
    verifyTrial();
    if ([action isEqual:@"quit"]) {
        call(nullptr, "Quit", klass("UnityEngine", "Application"));
        return;
    }
    if (![now[@"status"] isEqual:@"idle"] || [now[@"loading"] boolValue])
        throw "not idle";
    if ([now[@"confirm"] length])
        throw "confirmation requires player";
    if ([action isEqual:@"new"] && ![now[@"running"] boolValue] && [now[@"menu"] boolValue] &&
        [now[@"view"] isEqual:@"MainMenuView"]) {
        openArchetypes();
    } else if ([action isEqual:@"select"] && [now[@"archetypes"] count]) {
        int index = [now[@"archetypes"][0] intValue];
        for (P a : objects("", "ArchetypeSelectButton")) {
            if (!value<bool>(field(a, "IsCustomCharacterButton"), "Boolean") &&
                value<int>(field(a, "selectionIndex"), "Int32") == index) {
                invokeOne(require(first("FourArchetypeSelector"), "selector"), "SelectArchetype", a);
                return;
            }
        }
        throw "missing archetype";
    } else if ([action isEqual:@"start"] && [now[@"selected"] boolValue]) {
        call(require(first("FourArchetypeSelector"), "selector"), "OnArchetypeContinueButtonPressed");
    } else if ([action isEqual:@"intro"] && [now[@"view"] isEqual:@"SpecialView"] &&
               [now[@"running"] boolValue] && waitingForIntroClick()) {
        call(nullptr, "WasClicked", klass("", "RedButtonSwitch"));
    } else if ([action isEqual:@"tutorial"] && [now[@"tutorial"] boolValue]) {
        call(require(first("ConventionTutorialScreenFiddler"), "tutorial"), "ScreenGoAway");
    } else if ([action isEqual:@"save"] && [now[@"canSave"] boolValue] && ![now[@"lobby"] boolValue]) {
        API(string_new, P, S);
        invokeOne(require(first("SunshinePersistence"), "persistence"), "Save", string_new("AI-Trial"));
    } else if ([action isEqual:@"resume"] && ![now[@"running"] boolValue] && [now[@"menu"] boolValue] &&
               [now[@"view"] isEqual:@"MainMenuView"]) {
        call(require(first("SunshinePersistence"), "persistence"), "LoadNewest");
    } else
        throw "control disallowed";
}
