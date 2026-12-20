// The login Keychain holds the Zhipu API key. No operation returns it to the caller.
#import <Foundation/Foundation.h>
#import <Security/Security.h>
#include <unistd.h>

static NSDictionary *identity() {
    return @{
        (__bridge id)kSecClass : (__bridge id)kSecClassGenericPassword,
        (__bridge id)kSecAttrService : @"com.xgyutu.disco-elysium-ai-agent.zhipu",
        (__bridge id)kSecAttrAccount : @"open.bigmodel.cn / glm-5.3-flash",
        (__bridge id)kSecAttrSynchronizable : @NO
    };
}
static OSStatus lookup(NSData **out) {
    NSMutableDictionary *q = [identity() mutableCopy];
    q[(__bridge id)kSecReturnData] = @YES;
    q[(__bridge id)kSecMatchLimit] = (__bridge id)kSecMatchLimitOne;
    CFTypeRef data = nullptr;
    OSStatus status = SecItemCopyMatching((__bridge CFDictionaryRef)q, &data);
    if (status == errSecSuccess)
        *out = CFBridgingRelease(data);
    return status;
}
static bool valid(NSData *value) {
    if (!value.length || value.length > 4096)
        return false;
    const unsigned char *p = (const unsigned char *)value.bytes;
    for (NSUInteger i = 0; i < value.length; ++i)
        if (p[i] < 33 || p[i] > 126)
            return false;
    return true;
}
static int writeKey(NSData *value, bool replace) {
    if (!valid(value))
        return 5;
    NSMutableDictionary *q = [identity() mutableCopy];
    q[(__bridge id)kSecAttrLabel] = @"Disco AI · 智谱 API Key";
    q[(__bridge id)kSecValueData] = value;
    OSStatus s = SecItemAdd((__bridge CFDictionaryRef)q, nullptr);
    if (s == errSecDuplicateItem && replace) {
        NSDictionary *change = @{(__bridge id)kSecValueData : value};
        s = SecItemUpdate((__bridge CFDictionaryRef)identity(), (__bridge CFDictionaryRef)change);
    }
    if (s != errSecSuccess && s != errSecDuplicateItem)
        return 3;
    NSData *stored = nil;
    return lookup(&stored) == errSecSuccess && [stored isEqualToData:value] ? 0 : 4;
}

@interface NoRedirect : NSObject <NSURLSessionTaskDelegate>
@end
@implementation NoRedirect
- (void)URLSession:(NSURLSession *)session
                          task:(NSURLSessionTask *)task
    willPerformHTTPRedirection:(NSHTTPURLResponse *)response
                    newRequest:(NSURLRequest *)request
             completionHandler:(void (^)(NSURLRequest *))handler {
    handler(nil);
}
@end

static int post(NSData *payload, NSData *secret) {
    if (payload.length > 65536 || !valid(secret))
        return 5;
    id data = [NSJSONSerialization JSONObjectWithData:payload options:0 error:nil];
    if (![data isKindOfClass:NSDictionary.class] || ![data[@"model"] isEqual:@"glm-5.3-flash"] ||
        ![data[@"messages"] isKindOfClass:NSArray.class] ||
        ![data[@"max_tokens"] isKindOfClass:NSNumber.class] ||
        [data[@"max_tokens"] integerValue] > 2048 || [data[@"max_tokens"] integerValue] < 1 ||
        data[@"tools"] || data[@"stream"])
        return 5;
    NSString *key = [[NSString alloc] initWithData:secret encoding:NSASCIIStringEncoding];
    NSURL *url = [NSURL URLWithString:@"https://open.bigmodel.cn/api/paas/v4/chat/completions"];
    NSMutableURLRequest *req = [NSMutableURLRequest requestWithURL:url];
    req.HTTPMethod = @"POST";
    req.HTTPBody = payload;
    [req setValue:@"application/json" forHTTPHeaderField:@"Content-Type"];
    [req setValue:[@"Bearer " stringByAppendingString:key] forHTTPHeaderField:@"Authorization"];
    NSURLSessionConfiguration *cfg = [NSURLSessionConfiguration ephemeralSessionConfiguration];
    cfg.timeoutIntervalForRequest = 55;
    cfg.timeoutIntervalForResource = 55;
    cfg.URLCache = nil;
    cfg.HTTPCookieStorage = nil;
    cfg.URLCredentialStorage = nil;
    NSURLSession *api = [NSURLSession sessionWithConfiguration:cfg
                                                      delegate:[NoRedirect new]
                                                 delegateQueue:nil];
    dispatch_semaphore_t done = dispatch_semaphore_create(0);
    __block NSData *response = nil;
    __block NSInteger status = 0;
    [[api dataTaskWithRequest:req
            completionHandler:^(NSData *body, NSURLResponse *reply, NSError *error) {
              if (!error && [reply isKindOfClass:NSHTTPURLResponse.class]) {
                  status = ((NSHTTPURLResponse *)reply).statusCode;
                  if (status == 200 && body.length <= 1048576)
                      response = body;
              }
              dispatch_semaphore_signal(done);
            }] resume];
    long expired = dispatch_semaphore_wait(done, dispatch_time(DISPATCH_TIME_NOW, 57 * NSEC_PER_SEC));
    [api invalidateAndCancel];
    if (expired || !status)
        return 6;
    if (status != 200) {
        printf("{\"http_status\":%ld}", (long)status);
        return 0;
    }
    if (!response ||
        [response rangeOfData:secret options:0 range:NSMakeRange(0, response.length)].location !=
            NSNotFound)
        return 6;
    [NSFileHandle.fileHandleWithStandardOutput writeData:response];
    return 0;
}

int main(int argc, const char *argv[]) {
    @autoreleasepool {
        if (argc != 2)
            return 5;
        NSString *action = @(argv[1]);
        if ([action isEqual:@"forget"]) {
            OSStatus s = SecItemDelete((__bridge CFDictionaryRef)identity());
            return s == errSecSuccess || s == errSecItemNotFound ? 0 : 3;
        }
        if ([action isEqual:@"add"] || [action isEqual:@"save"]) {
            if (isatty(STDIN_FILENO))
                return 5;
            return writeKey([NSFileHandle.fileHandleWithStandardInput readDataToEndOfFile],
                            [action isEqual:@"save"]);
        }
        if (![action isEqual:@"check"] && ![action isEqual:@"request"])
            return 5;
        NSData *secret = nil;
        OSStatus s = lookup(&secret);
        if (s == errSecItemNotFound)
            return 2;
        if (s != errSecSuccess || !valid(secret))
            return 3;
        if ([action isEqual:@"check"])
            return 0;
        if (isatty(STDIN_FILENO) || isatty(STDOUT_FILENO))
            return 5;
        return post([NSFileHandle.fileHandleWithStandardInput readDataToEndOfFile], secret);
    }
}
