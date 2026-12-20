// A second click must be a specific input requested by the game, never a screen coordinate.
static NSString *advanceSignal(NSDictionary *state, P &conversationView) {
    conversationView = nullptr;
    if (!enabled || !armed || !interactive() ||
        (controlFD >= 0 && ![hudView.config[@"advance"] boolValue]) || [state[@"confirm"] length] ||
        [state[@"loadingSave"] boolValue] || [state[@"loadUnknown"] boolValue] ||
        [state[@"loading"] boolValue] || [state[@"inMenu"] boolValue])
        return nil;
    bool idle = [state[@"status"] isEqual:@"idle"];
    bool dialogue = [state[@"status"] isEqual:@"dialogue"];
    NSArray *options = state[@"options"];
    if ((!idle && !dialogue) || options.count > 1 ||
        (options.count == 1 && ![options[0][@"continue"] boolValue]))
        return nil;
    try {
        P v = call(nullptr, "GetCurrentView", klass("Sunshine.Views", "ViewController"));
        if (!v)
            return nil;
        if (idle) {
            if (cls(v) != klass("Sunshine.Views", "SpecialView") || !waitingForIntroClick() ||
                !value<bool>(call(first("World"), "get_isRunning"), "Boolean") ||
                value<bool>(call(nullptr, "get_IsLoadingLevel", klass("", "World")), "Boolean") ||
                confirmation().length)
                return nil;
            return @"intro";
        }
        if (cls(v) != klass("Sunshine.Views", "DialogueView") || confirmation().length)
            return nil;
        P manager = klass("PixelCrushers.DialogueSystem", "DialogueManager");
        P view = call(nullptr, "get_conversationView", manager);
        if (!view || !value<bool>(call(view, "get_isWaitingForContinue"), "Boolean") ||
            value<bool>(call(nullptr, "IsDialogueSystemInputDisabled", manager), "Boolean") ||
            value<bool>(field(view, "isPlayingResponseMenuSequence"), "Boolean"))
            return nil;
        // A temporarily disabled response can be a check or a menu still being laid out.
        for (P response : objects("", "SunshineResponseButton"))
            if (value<bool>(call(response, "get_isActiveAndEnabled"), "Boolean"))
                return nil;
        conversationView = view;
        return @"subtitle";
    } catch (S) {
        return nil;
    }
}
