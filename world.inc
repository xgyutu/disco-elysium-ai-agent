// Navigation uses a single game-native interaction. No cursor, teleport or forced dialogue.
struct Position {
    float x, y, z;
};
static Position position(P obj) {
    API(object_unbox, P, P);
    API(class_value_size, int, P, uint32_t *);
    uint32_t alignment = 0;
    if (cls(obj) != klass("UnityEngine", "Vector3") ||
        class_value_size(cls(obj), &alignment) != sizeof(Position))
        throw "position";
    return *static_cast<Position *>(object_unbox(obj));
}
// A ground click requires a nav point under the cursor. Interact uses the entity's
// own destination. Only accept that case when the character is otherwise free.
static bool readyForEntity(P play, P actor, bool groundMovement) {
    try {
        if (!value<bool>(call(play, "get_isActiveAndEnabled"), "Boolean") ||
            value<bool>(field(play, "isTeleporting"), "Boolean") ||
            value<bool>(field(play, "EnvironmentTriggerActive"), "Boolean") ||
            value<int>(call(field(play, "inputLocks"), "get_Count"), "Int32") != 0 ||
            !value<bool>(call(nullptr, "get_isReady", klass("Sunshine", "AreaManager")), "Boolean") ||
            value<bool>(field(actor, "movementCommandLock"), "Boolean") ||
            value<bool>(call(actor, "get_IsDestinationSetBySequence"), "Boolean"))
            return false;
        P cam = call(nullptr, "get_Current", klass("FortressOccident", "CameraController"));
        P nav = call(actor, "get_characterNavigator");
        P input = first("InputManager", "Voidforge");
        if (!cam || !nav || !input || value<bool>(call(cam, "get_IsLocked"), "Boolean") ||
            value<bool>(call(input, "get_IsLoading"), "Boolean") ||
            !value<bool>(call(nav, "get_isReady"), "Boolean") ||
            !value<bool>(call(nav, "get_isOnNavMesh"), "Boolean") ||
            value<bool>(call(nav, "get_hasPath"), "Boolean"))
            return false;
        if (groundMovement)
            return true;
        P pointer = call(nullptr, "get_pointer", klass("Voidforge", "InputManager"));
        return pointer && value<bool>(call(pointer, "get_isActive"), "Boolean") &&
               !call(pointer, "get_navPoint");
    } catch (S) {
        return false;
    }
}
static void inspectWorld(NSMutableDictionary *state, std::map<int, P> &targets) {
    state[@"canInvestigate"] = @NO;
    if ([state[@"loadingSave"] boolValue] || [state[@"loadUnknown"] boolValue] ||
        [state[@"loading"] boolValue] || [state[@"inMenu"] boolValue])
        return;
    P world = first("World");
    if (!world || !value<bool>(call(world, "get_isRunning"), "Boolean"))
        return;
    P view = call(nullptr, "GetCurrentView", klass("Sunshine.Views", "ViewController"));
    if (!view || cls(view) != klass("Sunshine.Views", "ClearView") || confirmation().length)
        return;
    P play = first("GameController", "Sunshine");
    if (!play || !value<bool>(call(nullptr, "CanSave", klass("", "SunshinePersistence")), "Boolean"))
        return;
    bool canMove = value<bool>(call(play, "get_canMove"), "Boolean");
    bool moving = value<bool>(call(play, "get_isMoving"), "Boolean");
    state[@"worldLocked"] = @(value<bool>(call(play, "IsWorldInputDisabled"), "Boolean"));
    state[@"blockedByOrb"] = @(value<bool>(
        call(nullptr, "HasOrbsBlockingTequilaMovement", klass("", "GlobalOrbManager")), "Boolean"));
    state[@"canMove"] = @(canMove);
    state[@"moving"] = @(moving);
    P actor = call(nullptr, "get_Main", klass("FortressOccident", "Character"));
    if (!actor)
        return;
    Position here = position(call(actor, "get_position"));
    state[@"position"] = @[ @(lround(here.x * 10)), @(lround(here.y * 10)), @(lround(here.z * 10)) ];
    if (moving || [state[@"worldLocked"] boolValue] || [state[@"blockedByOrb"] boolValue] ||
        !readyForEntity(play, actor, canMove))
        return;
    state[@"canInvestigate"] = @YES;
    if (!getenv("DE_EXPLORE"))
        return;
    NSMutableArray *options = [NSMutableArray array];
    P basic = klass("FortressOccident", "BasicEntity");
    for (P entity : objects("FortressOccident", "BasicEntity")) {
        if (!entity || cls(entity) != basic)
            continue;
        if (!value<bool>(call(entity, "get_isActiveAndEnabled"), "Boolean") ||
            !value<bool>(call(entity, "get_IsAccessible"), "Boolean") ||
            !value<bool>(call(entity, "get_CanInteract"), "Boolean") ||
            !value<bool>(call(entity, "get_HasDialogue"), "Boolean") ||
            !value<bool>(call(entity, "CanPlayDialogue"), "Boolean"))
            continue;
        Position there = position(call(entity, "get_InteractionCenterPoint"));
        float dist = hypotf(here.x - there.x, here.z - there.z);
        if (!isfinite(dist) || dist > 12.f || fabsf(here.y - there.y) > 3.f)
            continue;
        int key = value<int>(call(entity, "GetInstanceID"), "Int32");
        NSString *name = str(call(entity, "get_name"));
        if (!name.length)
            continue;
        targets[key] = entity;
        [options addObject:@{
            @"id" : @(key),
            @"text" : name,
            @"distance" : @(lround(dist * 10)),
            @"continue" : @NO
        }];
        if (options.count == 16)
            break;
    }
    [options sortUsingDescriptors:@[ [NSSortDescriptor sortDescriptorWithKey:@"id" ascending:YES] ]];
    state[@"nearby"] = options;
}
static void interact(P obj) {
    // ClickEventData is nested under Interactable, so resolve it from the method.
    API(class_get_method_from_name, P, P, S, int);
    API(class_is_valuetype, bool, P);
    API(class_value_size, int, P, uint32_t *);
    API(class_get_name, S, P);
    API(class_get_declaring_type, P, P);
    API(method_get_param, P, P, uint32_t);
    API(class_from_type, P, P);
    P method = require(class_get_method_from_name(cls(obj), "Interact", 1), "Interact");
    P event = require(class_from_type(method_get_param(method, 0)), "click event type");
    if (!class_is_valuetype(event) || strcmp(class_get_name(event), "ClickEventData") ||
        class_get_declaring_type(event) != klass("FortressOccident", "Interactable"))
        throw "interaction signature";
    // Default value of the struct (isDoubleClick=false).
    alignas(16) unsigned char singleClick[16] = {};
    uint32_t alignment = 0;
    int bytes = class_value_size(event, &alignment);
    if (bytes <= 0 || bytes > 16 || alignment > 16)
        throw "interaction size";
    if (!value<bool>(invoke(obj, method, singleClick), "Boolean"))
        throw "interaction rejected";
}
