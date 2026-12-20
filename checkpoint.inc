// Identify a load by data that the engine itself has read. Only hashes leave the game.
#include <CommonCrypto/CommonDigest.h>
static NSString *hashText(NSString *s) {
    if (!s.length)
        return @"";
    NSData *bytes = [s dataUsingEncoding:NSUTF8StringEncoding];
    unsigned char digest[CC_SHA256_DIGEST_LENGTH];
    CC_SHA256(bytes.bytes, (CC_LONG)bytes.length, digest);
    NSMutableString *hex = [NSMutableString string];
    for (unsigned char v : digest)
        [hex appendFormat:@"%02x", v];
    return hex;
}
static P property(P component, P type, S name) {
    API(class_get_field_from_name, P, P, S);
    API(field_get_value_object, P, P, P);
    API(field_get_flags, int, P);
    P meta = class_get_field_from_name(type, name);
    if (!meta)
        return nullptr;
    if (field_get_flags(meta) & 0x10)
        return field_get_value_object(meta, nullptr);
    return component ? field_get_value_object(meta, component) : nullptr;
}
static NSString *capturedName, *capturedData;
static NSUInteger captureGeneration = 0;
// Sample a cached singleton while a load screen is active. Do not scan scene objects here.
static void sampleLoad() {
    static bool previous = false;
    static int tail = 0;
    P k = klass("", "SunshinePersistence");
    P obj = property(nullptr, k, "singleton");
    if (!obj || cls(obj) != k)
        return;
    bool loading = value<bool>(field(obj, "IsLoading"), "Boolean");
    P lm = klass("", "SunshinePersistenceLoadDataManager");
    P instance = property(nullptr, lm, "singleton");
    if (instance && cls(instance) != lm)
        instance = nullptr;
    P json = property(instance, lm, "jsonSaveGameString");
    static P lastPayload = nullptr;
    bool gotPayload = json && lastPayload != json;
    lastPayload = json;
    if ((loading && !previous) || (gotPayload && !loading && !previous && !tail)) {
        capturedData = nil;
        capturedName = nil;
        captureGeneration++;
        tail = 32;
    }
    previous = loading;
    if (gotPayload) {
        NSString *h = hashText(str(json));
        if (h.length)
            capturedData = h;
    }
    if (!loading && tail <= 0)
        return;
    if (!loading)
        tail--;
    if (capturedName)
        return;
    API(string_new, P, S);
    P data = field(obj, "saveGameLoadedData");
    if (!data)
        return;
    P suffix = string_new(".2nd.ntwtf.json");
    if (!value<bool>(invokeOne(data, "HasDataWithSuffix", suffix), "Boolean"))
        return;
    NSString *n = str(invokeOne(data, "GetFilenameBasedOnSuffix", suffix)).lastPathComponent;
    if ([n hasSuffix:@".2nd.ntwtf.json"])
        capturedName = hashText([n substringToIndex:n.length - [@".2nd.ntwtf.json" length]]);
}
static void inspectLoad(NSMutableDictionary *s) {
    static bool previous = false, started = false;
    static NSUInteger observed = 0;
    static NSUInteger epoch = 0;
    static NSString *nameHash = @"", *dataHash = @"";
    static P priorString = nullptr;
    static int capture = 0;
    static NSString *source = @"";
    try {
        P persistence = first("SunshinePersistence");
        if (!persistence)
            return;
        P loading = property(persistence, cls(persistence), "IsLoading");
        bool busy = loading && value<bool>(loading, "Boolean");
        P main = first("World");
        bool running = main && value<bool>(call(main, "get_isRunning"), "Boolean");
        P manager = klass("", "SunshinePersistenceLoadDataManager");
        P instance = first("SunshinePersistenceLoadDataManager");
        P json = property(instance, manager, "jsonSaveGameString");
        P prefix = property(instance, manager, "FILENAME_PREFIX");
        NSString *candidate = str(prefix).lastPathComponent;
        NSString *fileHash = hashText(candidate);
        bool fresh = (busy && !previous) || observed != captureGeneration;
        observed = captureGeneration;
        if (fresh || (started && !running && !busy && !previous)) {
            epoch++;
            source = @"";
            capture = fresh ? 24 : 0;
            nameHash = @"";
            dataHash = @"";
            priorString = nullptr;
        }
        if (capturedData.length && (busy || capture > 0))
            dataHash = capturedData;
        if (capturedName.length && (busy || capture > 0)) {
            nameHash = capturedName;
            source = @"sample";
        }
        if ((busy || capture > 0) && !nameHash.length) {
            API(string_new, P, S);
            if (capture > 0)
                capture--;
            P data = property(persistence, cls(persistence), "saveGameLoadedData");
            if (data) {
                try {
                    P suffix = string_new(".2nd.ntwtf.json");
                    if (value<bool>(invokeOne(data, "HasDataWithSuffix", suffix), "Boolean")) {
                        NSString *n =
                            str(invokeOne(data, "GetFilenameBasedOnSuffix", suffix)).lastPathComponent;
                        if ([n hasSuffix:@".2nd.ntwtf.json"]) {
                            nameHash =
                                hashText([n substringToIndex:n.length - [@".2nd.ntwtf.json" length]]);
                            source = @"entry";
                        }
                    }
                } catch (S) {
                }
            }
            if (testSaves)
                s[@"loadingSource"] = @{
                    @"attached" : @(instance != nullptr),
                    @"data" : @(data != nullptr),
                    @"json" : @(json != nullptr),
                    @"prefix" : @(prefix != nullptr)
                };
        }
        if (busy || capture > 0 || (json && json != priorString) ||
            (running && (!started || previous))) {
            if (json && json != priorString) {
                NSString *h = hashText(str(json));
                if (h.length && ![h isEqual:dataHash]) {
                    if (!busy && !previous && !capture && started)
                        epoch++;
                    dataHash = h;
                }
            }
            if (fileHash.length && !nameHash.length) {
                nameHash = fileHash;
                source = @"prefix";
            }
        }
        started = running;
        previous = busy;
        priorString = json;
        s[@"loadEpoch"] = @(epoch);
        s[@"loadingSave"] = @(busy);
        s[@"inWorld"] = @(running);
        if (nameHash.length) {
            s[@"loadedName"] = nameHash;
            s[@"nameSource"] = source;
        }
        if (dataHash.length)
            s[@"loadedData"] = dataHash;
    } catch (S) {
        s[@"loadUnknown"] = @YES;
    }
}
