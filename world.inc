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
static bool readyForEntity(P play, P actor) {
    try {
        if (!value<bool>(call(play, "get_isActiveAndEnabled"), "Boolean") ||
            value<bool>(field(play, "isTeleporting"), "Boolean") ||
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
            !value<bool>(call(nav, "get_isOnNavMesh"), "Boolean"))
            return false;
        return true;
    } catch (S) {
        return false;
    }
}
// Use the character's own navigation mesh. Incomplete paths across walls are not routes.
static Position destinationFor(P entity, Position here) {
    API(class_get_method_from_name, P, P, S, int);
    API(method_get_param, P, P, unsigned);
    API(class_from_type, P, P);
    API(class_get_name, S, P);
    API(class_is_valuetype, bool, P);
    API(object_new, P, P);
    API(object_unbox, P, P);
    P method = require(
        class_get_method_from_name(klass("FortressOccident", "GameEntity"), "GetInteractionLocation", 1),
        "method");
    P type = require(class_from_type(method_get_param(method, 0)), "location");
    if (strcmp(class_get_name(type), "Location") || !class_is_valuetype(type))
        throw "unknown location";
    P source = require(object_new(type), "source");
    P set = require(class_get_method_from_name(type, "set_position", 1), "set_position");
    invoke(object_unbox(source), set, &here);
    P dest = require(invoke(entity, method, object_unbox(source)), "dest");
    if (cls(dest) != type)
        throw "invalid destination";
    return {value<float>(field(dest, "_x"), "Single"), value<float>(field(dest, "_y"), "Single"),
            value<float>(field(dest, "_z"), "Single")};
}
static float routeLength(P agent, Position dest) {
    API(class_get_method_from_name, P, P, S, int);
    API(object_new, P, P);
    API(object_unbox, P, P);
    API(runtime_invoke, P, P, P, P *, P *);
    API(array_length, uint32_t, P);
    API(array_object_header_size, uint32_t, void);
    static P type = klass("UnityEngine.AI", "NavMeshPath");
    P pathObj = require(object_new(type), "path");
    call(pathObj, ".ctor");
    P m = require(class_get_method_from_name(cls(agent), "CalculatePath", 2), "CalculatePath");
    P argv[] = {&dest, pathObj}, err = nullptr;
    P result = runtime_invoke(m, agent, argv, &err);
    if (err || !value<bool>(result, "Boolean"))
        return -1;
    P status = call(pathObj, "get_status");
    if (cls(status) != klass("UnityEngine.AI", "NavMeshPathStatus") || *(int *)object_unbox(status) != 0)
        return -1;
    P corners = require(call(pathObj, "get_corners"), "corners");
    auto n = array_length(corners);
    if (!n || n > 4096)
        return -1;
    Position *pts = (Position *)((char *)corners + array_object_header_size());
    float dist = 0;
    for (unsigned j = 1; j < n; j++)
        dist +=
            hypotf(hypotf(pts[j].x - pts[j - 1].x, pts[j].z - pts[j - 1].z), pts[j].y - pts[j - 1].y);
    const auto &end = pts[n - 1];
    if (hypotf(end.x - dest.x, end.z - dest.z) > 2 || fabsf(end.y - dest.y) > 2.5)
        return -1;
    return dist;
}
// Sample reachable ground on the game's own navigation mesh, without teleporting.
static NSArray *scoutPoints(P nav, Position here) {
    API(class_get_method_from_name, P, P, S, int);
    API(object_new, P, P);
    API(object_unbox, P, P);
    API(runtime_invoke, P, P, P, P *, P *);
    P mesh = klass("UnityEngine.AI", "NavMesh"), hitType = klass("UnityEngine.AI", "NavMeshHit");
    P sample = require(class_get_method_from_name(mesh, "SamplePosition", 4), "SamplePosition");
    NSMutableArray *points = [NSMutableArray array];
    NSMutableSet *seen = [NSMutableSet set];
    for (float radius : {8.f, 11.313708f, 16.f, 24.f}) {
        for (int i = 0; i < 8; i++) {
            float angle = float(i) * float(M_PI / 4.0);
            Position candidate = {here.x + cosf(angle) * radius, here.y, here.z + sinf(angle) * radius};
            P hit = require(object_new(hitType), "NavMeshHit"), err = nullptr;
            float tolerance = 2.5f;
            int mask = -1;
            P args[] = {&candidate, object_unbox(hit), &tolerance, &mask};
            P found = runtime_invoke(sample, nullptr, args, &err);
            if (err || !value<bool>(found, "Boolean"))
                continue;
            Position dest = position(field(hit, "m_Position"));
            float length = -1;
            try {
                length = routeLength(nav, dest);
            } catch (S) {
                continue;
            }
            if (!isfinite(length) || length < 4 || length > 55)
                continue;
            NSArray *coords =
                @[ @(lround(dest.x * 10)), @(lround(dest.y * 10)), @(lround(dest.z * 10)) ];
            if ([seen containsObject:coords])
                continue;
            [seen addObject:coords];
            [points addObject:@{@"position" : coords, @"distance" : @(lround(length * 10))}];
        }
    }
    return points;
}

static void walkToPoint(Position dest) {
    API(class_get_method_from_name, P, P, S, int);
    API(method_get_param, P, P, unsigned);
    API(class_from_type, P, P);
    API(class_get_field_from_name, P, P, S);
    API(field_static_get_value, void, P, P);
    API(value_box, P, P, P);
    API(runtime_invoke, P, P, P, P *, P *);
    P play = require(first("GameController", "Sunshine"), "controller");
    P move = require(class_get_method_from_name(cls(play), "MoveToTarget", 5), "MoveToTarget");
    P modeType = class_from_type(method_get_param(move, 1));
    P purposeType = class_from_type(method_get_param(move, 2));
    if (modeType != klass("Sunshine", "MovementMode"))
        throw "movement mode";
    int mode = 0, purpose = 0;
    field_static_get_value(require(class_get_field_from_name(modeType, "RUN"), "RUN"), &mode);
    field_static_get_value(require(class_get_field_from_name(purposeType, "UNIVERSAL"), "UNIVERSAL"),
                           &purpose);
    P boxed = require(value_box(klass("UnityEngine", "Vector3"), &dest), "Vector3");
    bool first = false, second = false;
    P args[] = {boxed, &mode, &purpose, &first, &second}, err = nullptr;
    runtime_invoke(move, play, args, &err);
    if (err)
        throw "movement rejected";
}
static void inspectWorld(NSMutableDictionary *state, std::map<int, P> &targets, NSData *raw) {
    API(class_is_assignable_from, bool, P, P);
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
    if (!play)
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
    if (moving) {
        try {
            P navigator = call(actor, "get_characterNavigator");
            state[@"sprinting"] = @(value<bool>(call(navigator, "get_isRunning"), "Boolean"));
            P walker = call(navigator, "get_GetNavAgent");
            float remaining = value<float>(call(walker, "get_remainingDistance"), "Single");
            if (isfinite(remaining) && remaining >= 0 && remaining < 10000)
                state[@"remaining"] = @(lround(remaining));
        } catch (S) {
        }
    }
    if (moving || [state[@"worldLocked"] boolValue] || [state[@"blockedByOrb"] boolValue] ||
        !readyForEntity(play, actor))
        return;
    state[@"canInvestigate"] = @YES;
    if (!getenv("DE_EXPLORE"))
        return;
    NSMutableArray *options = [NSMutableArray array], *opened = [NSMutableArray array];
    P npc = klass("FortressOccident", "Character"),
      transition = klass("FortressOccident", "TransitionEntity"),
      door = klass("FortressOccident", "Door"), container = klass("Sunshine", "ContainerSource");
    P nav = call(call(actor, "get_characterNavigator"), "get_GetNavAgent");
    // Cache only distances, never Unity object pointers. Revalidate before acting.
    static NSMutableDictionary *paths = nil;
    static NSArray *origin;
    static NSArray *points;
    static double calculated = 0;
    double now = NSProcessInfo.processInfo.systemUptime;
    NSArray *start = @[
        state[@"position"], state[@"loadEpoch"] ?: @0,
        @(value<int>(call(actor, "GetInstanceID"), "Int32"))
    ];
    if (![start isEqual:origin] || now - calculated > 45) {
        paths = [NSMutableDictionary dictionary];
        points = nil;
        origin = start;
        calculated = now;
    }
    NSNumber *requested = nil;
    if (raw) {
        id pending = [NSJSONSerialization JSONObjectWithData:raw options:0 error:nil];
        if ([pending isKindOfClass:NSDictionary.class])
            requested = pending[@"id"];
    }
    for (P entity : objects("FortressOccident", "BasicEntity")) {
        if (!entity || entity == actor)
            continue;
        try {
            P type = cls(entity);
            bool isNpc = class_is_assignable_from(npc, type);
            bool isTransition = class_is_assignable_from(transition, type);
            bool isDoor = class_is_assignable_from(door, type);
            bool isContainer = class_is_assignable_from(container, type);
            if (!value<bool>(call(entity, "get_isActiveAndEnabled"), "Boolean") ||
                !value<bool>(call(entity, "get_IsAccessible"), "Boolean") ||
                !value<bool>(call(entity, "get_CanInteract"), "Boolean"))
                continue;
            NSString *kind = @"object", *area = @"";
            if (isTransition) {
                if (value<bool>(field(entity, "IsLocked"), "Boolean"))
                    continue;
                area = str(field(entity, "area"));
                if (!area.length)
                    continue;
                kind = @"exit";
            } else if (isDoor) {
                if (value<bool>(call(entity, "get_IsOpen"), "Boolean")) {
                    [opened addObject:@(value<int>(call(entity, "GetInstanceID"), "Int32"))];
                    continue;
                }
                if (value<bool>(call(entity, "get_IsLocked"), "Boolean") ||
                    value<bool>(call(entity, "get_IsInTransition"), "Boolean"))
                    continue;
                kind = @"door";
            } else if (isContainer) {
                kind = @"container";
            } else {
                if (!value<bool>(call(entity, "get_HasDialogue"), "Boolean") ||
                    !value<bool>(call(entity, "CanPlayDialogue"), "Boolean"))
                    continue;
                if (isNpc)
                    kind = @"person";
            }
            int key = value<int>(call(entity, "GetInstanceID"), "Int32");
            NSString *name = str(call(entity, "get_name"));
            if (!name.length)
                continue;
            if ([name isEqual:@"Mailbox Prefab"] || [name isEqual:@"Kineema"] ||
                [name isEqual:@"Monument"] || [name isEqual:@"Plaza Tiretracks"])
                kind = @"object";
            NSNumber *distance = paths[@(key)];
            if (!distance || [requested isEqual:@(key)]) {
                Position there =
                    isNpc ? position(call(entity, "get_position")) : destinationFor(entity, here);
                if (!isfinite(there.x) || !isfinite(there.z) || !isfinite(there.y))
                    continue;
                float length = routeLength(nav, there);
                // A different valid landing point should not invalidate a pending choice.
                if (!isfinite(length) || length < 0)
                    distance = @(-1);
                else if (!distance || distance.intValue < 0)
                    distance = @(lround(length * 10));
                paths[@(key)] = distance;
            }
            if (distance.intValue < 0)
                continue;
            targets[key] = entity;
            [options addObject:[@{
                         @"id" : @(key),
                         @"text" : name,
                         @"kind" : kind,
                         @"to" : area,
                         @"distance" : distance,
                         @"continue" : @NO
                     } mutableCopy]];
        } catch (S) {
            continue;
        }
    }
    [options sortUsingDescriptors:@[ [NSSortDescriptor sortDescriptorWithKey:@"id" ascending:YES] ]];
    state[@"nearby"] = options;
    state[@"openDoors"] = [opened sortedArrayUsingSelector:@selector(compare:)];
    if (!points) {
        try {
            points = scoutPoints(nav, here);
        } catch (S) {
            points = @[];
        }
    }
    state[@"waypoints"] = points;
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
    // Request native double-click navigation only for the known single-Boolean layout.
    alignas(16) unsigned char clickData[16] = {};
    uint32_t alignment = 0;
    int bytes = class_value_size(event, &alignment);
    if (bytes <= 0 || bytes > 16 || alignment > 16)
        throw "interaction size";
    API(class_get_field_from_name, P, P, S);
    API(field_get_type, P, P);
    P flag = class_get_field_from_name(event, "isDoubleClick");
    if (bytes == 1 && flag && class_from_type(field_get_type(flag)) == klass("System", "Boolean"))
        clickData[0] = 1;
    if (!value<bool>(invoke(obj, method, clickData), "Boolean"))
        throw "interaction rejected";
}
