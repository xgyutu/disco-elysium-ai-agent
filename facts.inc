// Whitelisted reads only. Missing optional data is omitted, never invented.
static double statValue(S type, S getter) {
    double out = value<double>(call(nullptr, getter, klass("Sunshine.Dialogue", type)), "Double");
    if (!isfinite(out))
        throw "nonfinite stat";
    return out;
}
static void addFacts(NSMutableDictionary *state) {
    try {
        state[@"day"] = @(statValue("DaytimeLuaFunctions", "DayCount"));
        state[@"hour"] = @(statValue("DaytimeLuaFunctions", "HourCount"));
    } catch (S) {
    }
    try {
        state[@"endurance"] = @(statValue("CharacterLuaFunctions", "CurrentEndurance"));
        state[@"volition"] = @(statValue("CharacterLuaFunctions", "CurrentVolition"));
    } catch (S) {
    }
    try {
        state[@"money"] = @(statValue("MoneyLuaFunctions", "MoneyAmount"));
    } catch (S) {
    }
    try {
        P app = first("ApplicationManager", "FortressOccident");
        if (app) {
            P scene = call(app, "get_CurrentSceneProperties");
            NSString *area = scene ? str(call(scene, "get_DisplayName")) : nil;
            if (!area.length)
                area = str(call(app, "GetAreaId"));
            if (area.length)
                state[@"area"] = area;
        }
    } catch (S) {
    }
}
