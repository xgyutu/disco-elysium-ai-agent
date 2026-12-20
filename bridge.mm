#import <AppKit/AppKit.h>
#include <dlfcn.h>
#include <unistd.h>
#include <map>
#include <sys/stat.h>
#include <vector>
#include <cerrno>
using P = void *;
using S = const char *;
static P lib;
static NSString *folder;
static bool armed;
static NSString *path(NSString *file) { return [folder stringByAppendingPathComponent:file]; }
#include "hud.inc"
static P require(P p, S name) {
    if (!p)
        throw name;
    return p;
}
#define API(n, r, ...) static auto n = (r (*)(__VA_ARGS__))require(dlsym(lib, "il2cpp_" #n), #n)
static P klass(S ns, S name) {
    API(domain_get, P, void);
    API(domain_get_assemblies, P *, P, size_t *);
    API(assembly_get_image, P, P);
    API(class_from_name, P, P, S, S);
    size_t count = 0;
    P *all = domain_get_assemblies(domain_get(), &count);
    for (size_t i = 0; i < count; i++)
        if (P c = class_from_name(assembly_get_image(all[i]), ns, name))
            return c;
    throw name;
}
static P typeOf(P c) {
    API(class_get_type, P, P);
    API(type_get_object, P, P);
    return require(type_get_object(class_get_type(c)), "Type");
}
static P cls(P obj) {
    API(object_get_class, P, P);
    return object_get_class(require(obj, "null object"));
}
static P invoke(P obj, P method, P arg = nullptr) {
    API(runtime_invoke, P, P, P, P *, P *);
    API(method_get_name, S, P);
    P err = nullptr;
    P result = runtime_invoke(method, obj, arg ? &arg : nullptr, &err);
    if (err)
        throw method_get_name(method);
    return result;
}
static P methodWithArg(P owner, S name, P argClass) {
    API(class_get_methods, P, P, P *);
    API(method_get_param, P, P, uint32_t);
    API(method_get_param_count, uint32_t, P);
    API(method_get_name, S, P);
    API(class_from_type, P, P);
    API(class_is_assignable_from, bool, P, P);
    API(class_get_parent, P, P);
    API(method_is_generic, bool, P);
    for (P c = owner; c; c = class_get_parent(c)) {
        P it = nullptr;
        while (P m = class_get_methods(c, &it)) {
            if (strcmp(method_get_name(m), name) || method_get_param_count(m) != 1 ||
                method_is_generic(m))
                continue;
            P target = class_from_type(method_get_param(m, 0));
            if (target && class_is_assignable_from(target, argClass))
                return m;
        }
    }
    throw name;
}
static P invokeOne(P obj, S name, P arg) {
    return invoke(obj, methodWithArg(cls(obj), name, cls(arg)), arg);
}
static P call(P obj, S name, P owner = nullptr, P type = nullptr) {
    API(class_get_method_from_name, P, P, S, int);
    P c = owner ? owner : cls(obj);
    P m =
        type ? methodWithArg(c, name, klass("System", "Type")) : class_get_method_from_name(c, name, 0);
    return invoke(obj, require(m, name), type);
}
static P field(P obj, S name) {
    if (!obj)
        return nullptr;
    API(class_get_field_from_name, P, P, S);
    API(field_get_value_object, P, P, P);
    return field_get_value_object(require(class_get_field_from_name(cls(obj), name), name), obj);
}
template <class T> static T value(P obj, S expected) {
    API(object_unbox, P, P);
    if (cls(obj) != klass("System", expected))
        throw expected;
    return *(T *)object_unbox(obj);
}
static NSString *str(P obj) {
    if (!obj)
        return @"";
    API(string_chars, const unichar *, P);
    API(string_length, int, P);
    if (cls(obj) != klass("System", "String"))
        throw "String";
    return [NSString stringWithCharacters:string_chars(obj) length:string_length(obj)];
}
static std::vector<P> objects(S ns, S name) {
    API(array_length, uint32_t, P);
    API(array_object_header_size, uint32_t, void);
    static P unity = klass("UnityEngine", "Object");
    P arr = require(call(nullptr, "FindObjectsOfType", unity, typeOf(klass(ns, name))), name);
    uint32_t count = array_length(arr);
    if (count > 4096)
        throw "unexpected object count";
    P *items = (P *)((char *)arr + array_object_header_size());
    return std::vector<P>(items, items + count);
}
#include "trial.inc"
#include "world.inc"
#include "facts.inc"
#include "checkpoint.inc"
#include "deep.inc"
#include "level.inc"
static bool interactive() { return NSApp.active || (testSaves && getenv("DE_TRIAL_BACKGROUND")); }
#include "advance.inc"
static NSDictionary *snapshot(std::map<int, P> &buttons) {
    static P manager = klass("PixelCrushers.DialogueSystem", "DialogueManager");
    if (interactive()) {
        for (P c : objects("Sunshine", "Container")) {
            try {
                if (!value<bool>(call(c, "IsActive"), "Boolean"))
                    continue;
                P b = field(c, "takeAllButton");
                if (b && value<bool>(call(b, "get_isActiveAndEnabled"), "Boolean") &&
                    value<bool>(call(b, "IsInteractable"), "Boolean")) {
                    int key = value<int>(call(b, "GetInstanceID"), "Int32");
                    buttons[key] = b;
                    return @{@"status" : @"loot", @"loot" : @(key)};
                }
            } catch (S) {
                continue;
            }
        }
    }
    if (!interactive() || !value<bool>(call(nullptr, "get_hasInstance", manager), "Boolean") ||
        !value<bool>(call(nullptr, "get_isConversationActive", manager), "Boolean"))
        return @{@"status" : @"idle"};
    P sub = field(call(nullptr, "get_currentConversationState", manager), "subtitle");
    P entry = field(sub, "dialogueEntry"), fmt = field(sub, "formattedText"),
      who = field(sub, "speakerInfo");
    if (!entry || !fmt)
        return @{@"status" : @"waiting"};
    static P component = klass("UnityEngine", "Component");
    static P button = klass("UnityEngine.UI", "Button");
    NSMutableArray *options = [NSMutableArray array];
    for (S name : {"SunshineResponseButton", "SunshineContinueButton"}) {
        bool next = !strcmp(name, "SunshineContinueButton");
        for (P item : objects("", name)) {
            if (!item || !value<bool>(call(item, "get_isActiveAndEnabled"), "Boolean"))
                continue;
            P b = next ? field(item, "buttonComponent")
                       : call(item, "GetComponent", component, typeOf(button));
            if (!b || !value<bool>(call(b, "get_isActiveAndEnabled"), "Boolean") ||
                !value<bool>(call(b, "IsInteractable"), "Boolean"))
                continue;
            NSString *label = next ? @"继续" : str(call(item, "get_GetCleanText"));
            NSString *plain =
                [label stringByTrimmingCharactersInSet:NSCharacterSet.whitespaceAndNewlineCharacterSet];
            if (!plain.length || [plain hasPrefix:@"[锁定]"] || [plain hasPrefix:@"[已锁定]"] ||
                [plain hasPrefix:@"[鎖定]"] || [plain.lowercaseString hasPrefix:@"[locked]"])
                continue;
            int key = value<int>(call(b, "GetInstanceID"), "Int32");
            bool red = !next && value<bool>(call(item, "get_redCheck"), "Boolean");
            bool check = red || (!next && value<bool>(call(item, "get_whiteCheck"), "Boolean"));
            NSDictionary *roll = check ? rollInfo(item, red) : @{};
            if ([roll[@"locked"] boolValue])
                continue;
            buttons[key] = b;
            [options addObject:[@{
                         @"id" : @(key),
                         @"text" : label,
                         @"continue" : @(next),
                         @"check" : @(check),
                         @"roll" : roll,
                         @"seen" : @(!next && seenResponse(item)),

                     } mutableCopy]];
            if (!next)
                options.lastObject[@"_flags"] = responseWrites(item, options.lastObject);
        }
        if (options.count)
            break;
    }
    [options sortUsingDescriptors:@[ [NSSortDescriptor sortDescriptorWithKey:@"id" ascending:YES] ]];
    NSString *line = str(call(fmt, "get_text"));
    try {
        NSString *local = str(call(entry, "get_currentLocalizedDialogueText"));
        if (local.length && ![local containsString:@"[lua"] && ![local containsString:@"[var"])
            line = local;
    } catch (S) {
    }
    return @{
        @"status" : @"dialogue",
        @"speaker" : who ? str(call(who, "get_Name")) : @"",
        @"line" : line,
        @"options" : options,
        @"conversation" : @(value<int>(field(entry, "conversationID"), "Int32")),
        @"node" : @(value<int>(field(entry, "id"), "Int32"))
    };
}
static void publish(NSDictionary *state) {
    [[NSJSONSerialization dataWithJSONObject:state options:0
                                       error:nil] writeToFile:path(@"state") atomically:YES];
}
static void tick() {
    static bool closingTrial = false;
    if (closingTrial)
        return;
    ensureHUD();
    static NSDictionary *last;
    static NSString *token;
    static bool consumed, advanced, pressedContinue;
    static bool resumed = false;
    if (!lib) {
        NSString *binary = [NSBundle.mainBundle.privateFrameworksPath
            stringByAppendingPathComponent:@"GameAssembly.dylib"];
        if (binary.length)
            lib = dlopen(binary.fileSystemRepresentation, RTLD_NOLOAD | RTLD_NOW);
    }
    if (!lib)
        return;
    API(thread_current, P, void);
    if (!thread_current())
        return;
    static bool sampling = false;
    if (!sampling && (testSaves || controlFD >= 0)) {
        sampling = true;
        [NSTimer scheduledTimerWithTimeInterval:0.05
                                        repeats:YES
                                          block:^(NSTimer *watch) {
                                            if (closingTrial || !lib ||
                                                access(folder.fileSystemRepresentation, F_OK) ||
                                                !thread_current()) {
                                                [watch invalidate];
                                                return;
                                            }
                                            try {
                                                sampleLoad();
                                            } catch (S) {
                                            }
                                          }];
    }
    std::map<int, P> buttons;
    NSMutableDictionary *now = [snapshot(buttons) mutableCopy];
    now[@"active"] = @(interactive());
    now[@"enabled"] = @(enabled);
    if (testSaves || controlFD >= 0)
        inspectLoad(now);
    now[@"epoch"] = @(controlEpoch);
    if (!testSaves && controlFD >= 0 && [now[@"status"] isEqual:@"idle"]) {
        try {
            P v = call(nullptr, "GetCurrentView", klass("Sunshine.Views", "ViewController"));
            if (!resumed && !enabled && !controlEpoch && v &&
                cls(v) == klass("Sunshine.Views", "MainMenuView") && ![now[@"inWorld"] boolValue] &&
                ![now[@"loadingSave"] boolValue] && ![now[@"loadUnknown"] boolValue] &&
                first("MainMenuList") && !confirmation().length)
                now[@"canResume"] = @YES;
            if (v && (cls(v) == klass("Sunshine.Views", "LoadView") ||
                      cls(v) == klass("Sunshine.Views", "LobbyView")))
                now[@"resetMemory"] = @YES;
        } catch (S) {
        }
    }
    if (testSaves) {
        now[@"backgroundAllowed"] = @(getenv("DE_TRIAL_BACKGROUND") != nullptr);
        now[@"verifiedDirectory"] = verifyTrial();
        now[@"pid"] = @(getpid());
        if ([now[@"status"] isEqual:@"idle"])
            [now addEntriesFromDictionary:trialState()];
    }
    if ([now[@"status"] isEqual:@"dialogue"] && enabled) {
        NSString *prompt = confirmation();
        if (prompt.length)
            now[@"confirm"] = @"visible";
    }
    P waitingView = nullptr;
    NSString *advance = advanceSignal(now, waitingView);
    if (advance)
        now[@"advance"] = advance;
    // Validate and consume the same action even if a new file arrives during the scan.
    NSData *raw = [NSData dataWithContentsOfFile:path(@"action")];
    std::map<int, P> entities;
    if ([now[@"status"] isEqual:@"idle"] && interactive() &&
        (testSaves || (!enabled && controlFD >= 0 && [now[@"inWorld"] boolValue]) ||
         (resumed && !controlEpoch && [now[@"inWorld"] boolValue]) ||
         (enabled && getenv("DE_EXPLORE") &&
          (controlFD < 0 || [hudView.config[@"explore"] isEqual:@"unlimited"] ||
           [hudView.config[@"explore"] intValue] > 0))))
        inspectWorld(now, entities, raw);
    if (resumed && !controlEpoch && [now[@"canInvestigate"] boolValue]) {
        // One initial, read-only route preview after an explicit resume.
        resumed = false;
        [[NSJSONSerialization dataWithJSONObject:@{
            @"count" : @([now[@"nearby"] count]),
            @"position" : now[@"position"]
        }
                                         options:0
                                           error:nil] writeToFile:path(@"route-preview") atomically:YES];
    }
    if (sheetOwned) {
        if (sheetEpoch != controlEpoch || !enabled || !interactive() ||
            [now[@"loadingSave"] boolValue] || ![now[@"status"] isEqual:@"idle"] ||
            NSProcessInfo.processInfo.systemUptime - sheetStart > 15)
            sheetOwned = false;
        else if (inSheet()) {
            sheetSeen = true;
            if (!confirmation().length)
                now[@"autoSheet"] = @YES;
        } else if (sheetSeen)
            sheetOwned = false;
    }
    if (now[@"autoSheet"] || [now[@"options"] count] ||
        ([now[@"position"] count] && ![now[@"moving"] boolValue]) ||
        (testSaves && [now[@"canSave"] boolValue])) {
        addFacts(now);
        NSMutableDictionary *links = [NSMutableDictionary dictionary];
        deepFacts(now, links);
        connectGoals(now, entities, links);
        if (enabled && (testSaves || [hudView.config[@"leveling"] boolValue]))
            readUpgrades(now);
    }
    if (![now isEqual:last]) {
        // A queued choice belongs only to the exact snapshot that produced it.
        if (last)
            unlink(path(@"action").fileSystemRepresentation);
        last = now;
        token = NSUUID.UUID.UUIDString;
        consumed = advanced = pressedContinue = false;
        NSMutableDictionary *out = [now mutableCopy];
        out[@"token"] = token;
        publish(out);
        return;
    }
    if (!armed || (!testSaves && !interactive()))
        return;
    if (!raw)
        return;
    unlink(path(@"action").fileSystemRepresentation);
    NSDictionary *a = [NSJSONSerialization JSONObjectWithData:raw options:0 error:nil];
    if (![a isKindOfClass:NSDictionary.class] || ![token isEqual:a[@"token"]])
        return;
    if (!testSaves && !consumed && [now[@"canResume"] boolValue] && [a[@"control"] isEqual:@"resume"] &&
        !enabled && !controlEpoch) {
        consumed = resumed = true;
        call(require(first("SunshinePersistence"), "persistence"), "LoadNewest");
        return;
    }
    if (testSaves && [a[@"control"] isKindOfClass:NSString.class]) {
        if (!interactive() && ![a[@"control"] isEqual:@"quit"])
            return;
        consumed = true;
        testControl(a[@"control"], now);
        closingTrial = [a[@"control"] isEqual:@"quit"];
        publish(@{@"status" : @"submitted", @"action" : a[@"control"], @"token" : token});
        last = nil;
        return;
    }
    if (!enabled || !interactive() || [now[@"loadingSave"] boolValue] ||
        [now[@"loadUnknown"] boolValue] || [now[@"confirm"] length])
        return;
    if ([a[@"scout"] isKindOfClass:NSNumber.class] && !consumed && [now[@"canInvestigate"] boolValue]) {
        NSInteger index = [a[@"scout"] integerValue];
        NSArray *points = now[@"waypoints"];
        if (index < 1 || index > (NSInteger)points.count)
            return;
        NSArray *p = points[index - 1][@"position"];
        if (p.count != 3)
            return;
        Position dest = {[p[0] floatValue] / 10, [p[1] floatValue] / 10, [p[2] floatValue] / 10};
        P actor = call(nullptr, "get_Main", klass("FortressOccident", "Character"));
        P nav = call(call(actor, "get_characterNavigator"), "get_GetNavAgent");
        float distance = routeLength(nav, dest);
        if (!isfinite(distance) || distance < 4 || distance > 55)
            return;
        if (testSaves)
            verifyTrial();
        consumed = true;
        walkToPoint(dest);
        [[NSJSONSerialization dataWithJSONObject:@{
            @"token" : token,
            @"scout" : @(index)
        }
                                         options:0
                                           error:nil] writeToFile:path(@"scout-ack") atomically:YES];
        return;
    }
    if ([a[@"sheet"] isEqual:@"open"] && !consumed && !sheetOwned &&
        [now[@"canInvestigate"] boolValue] && [now[@"skillPoints"] intValue] > 0 &&
        (testSaves || [hudView.config[@"leveling"] boolValue])) {
        if (testSaves)
            verifyTrial();
        sheetEpoch = controlEpoch;
        sheetStart = NSProcessInfo.processInfo.systemUptime;
        sheetSeen = false;
        consumed = sheetOwned = true;
        toggleSheet();
        return;
    }
    if ([a[@"sheet"] isEqual:@"close"] && sheetOwned && now[@"autoSheet"] && inSheet()) {
        sheetOwned = false;
        toggleSheet();
        return;
    }
    if (a[@"skill"] && sheetOwned && now[@"autoSheet"] && inSheet() && !consumed &&
        (testSaves || [hudView.config[@"leveling"] boolValue])) {
        if (testSaves)
            verifyTrial();
        consumed = true;
        bool ok = levelSkill(a[@"skill"], now);
        [[NSJSONSerialization dataWithJSONObject:@{
            @"token" : token,
            @"skill" : a[@"skill"],
            @"ok" : @(ok)
        }
                                         options:0
                                           error:nil] writeToFile:path(@"level-ack") atomically:YES];
        sheetOwned = false;
        if (inSheet() && !confirmation().length)
            toggleSheet();
        return;
    }
    if (a[@"advance"]) {
        if (advanced || (consumed && !pressedContinue) || ![advance isEqual:a[@"advance"]] || a[@"id"] ||
            (pressedContinue && !waitingView))
            return;
        advanced = consumed = true;
        if ([advance isEqual:@"intro"])
            call(nullptr, "WasClicked", klass("", "RedButtonSwitch"));
        else if ([advance isEqual:@"subtitle"] && waitingView)
            call(waitingView, "HandleContinueButtonClick");
        else
            return;
        [[NSJSONSerialization dataWithJSONObject:@{@"token" : token, @"advance" : advance}
                                         options:0
                                           error:nil] writeToFile:path(@"advance-ack") atomically:YES];
        return;
    }
    if (consumed || ![a[@"id"] isKindOfClass:NSNumber.class])
        return;
    auto it = buttons.find([a[@"id"] intValue]);
    if (it != buttons.end()) {
        consumed = true;
        pressedContinue = [now[@"options"] count] == 1 && [now[@"options"][0][@"continue"] boolValue];
        call(it->second, "Press", klass("UnityEngine.UI", "Button"));
    } else {
        auto target = entities.find([a[@"id"] intValue]);
        if (target == entities.end() || !getenv("DE_EXPLORE"))
            return;
        consumed = true;
        interact(target->second);
    }
    [[NSJSONSerialization dataWithJSONObject:@{@"token" : token, @"id" : a[@"id"]} options:0
                                       error:nil] writeToFile:path(@"ack") atomically:YES];
}
__attribute__((constructor)) static void start() {
    if (!getenv("DE_SESSION") || strcmp(getprogname(), "Disco Elysium"))
        return;
    @autoreleasepool {
        folder = [NSString stringWithUTF8String:getenv("DE_SESSION")];
        armed = getenv("DE_AUTO") != nullptr;
        enabled = armed && !getenv("DE_PAUSED");
        if (armed && getenv("DE_PANEL_FD")) {
            int fd = atoi(getenv("DE_PANEL_FD"));
            if (fd >= 3 && fcntl(fd, F_SETFD, FD_CLOEXEC) == 0) {
                controlFD = fd;
                int one = 1;
                setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &one, sizeof(one));
            }
            unsetenv("DE_PANEL_FD");
        }
        if (getenv("DE_TRIAL_SAVES"))
            testSaves = [NSString stringWithUTF8String:getenv("DE_TRIAL_SAVES")];
        unsetenv("DYLD_INSERT_LIBRARIES");
        dispatch_async(dispatch_get_main_queue(), ^{
          [NSTimer scheduledTimerWithTimeInterval:0.6
                                          repeats:YES
                                            block:^(NSTimer *t) {
                                              if (access(folder.fileSystemRepresentation, F_OK)) {
                                                  setRunning(false);
                                                  if (controlFD >= 0) {
                                                      close(controlFD);
                                                      controlFD = -1;
                                                  }
                                                  if (panelShortcut) {
                                                      [NSEvent removeMonitor:panelShortcut];
                                                      panelShortcut = nil;
                                                  }
                                                  [hudWindow orderOut:nil];
                                                  [hudWindow.parentWindow removeChildWindow:hudWindow];
                                                  [t invalidate];
                                                  return;
                                              }
                                              try {
                                                  tick();
                                              } catch (S why) {
                                                  publish(@{@"status" : @"error", @"detail" : @(why)});
                                                  setRunning(false);
                                                  hudView.message = @"接口异常";
                                                  hudView.needsDisplay = YES;
                                                  [t invalidate];
                                              }
                                            }];
        });
    }
}
