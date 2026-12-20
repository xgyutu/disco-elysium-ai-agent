// A non-activating child window. No screen capture, global shortcuts or event taps.
#include <sys/socket.h>
#include <fcntl.h>
static bool enabled = false;
static int controlFD = -1;
static NSUInteger controlEpoch = 0;
static constexpr CGFloat panelHeight = 111;
static NSPanel *hudWindow;
static NSColor *ink(unsigned rgb, CGFloat alpha = 1) {
    return [NSColor colorWithRed:((rgb >> 16) & 255) / 255.0
                           green:((rgb >> 8) & 255) / 255.0
                            blue:(rgb & 255) / 255.0
                           alpha:alpha];
}
static NSDictionary *readJSON(NSString *name) {
    NSData *data = [NSData dataWithContentsOfFile:path(name)];
    if (!data)
        return nil;
    id obj = [NSJSONSerialization JSONObjectWithData:data options:0 error:nil];
    return [obj isKindOfClass:NSDictionary.class] ? obj : nil;
}
static void setRunning(bool run) {
    enabled = run;
    controlEpoch++;
    unlink(path(@"action").fileSystemRepresentation);
}
static void drawString(NSString *text, NSRect rect, CGFloat size, NSColor *color, bool number = false,
                       NSFontWeight weight = NSFontWeightMedium) {
    NSFont *font = number ? [NSFont monospacedDigitSystemFontOfSize:size weight:weight]
                          : [NSFont systemFontOfSize:size weight:weight];
    NSMutableParagraphStyle *style = [[NSMutableParagraphStyle alloc] init];
    style.lineBreakMode = NSLineBreakByTruncatingTail;
    [text drawInRect:rect
        withAttributes:@{
            NSFontAttributeName : font,
            NSForegroundColorAttributeName : color,
            NSParagraphStyleAttributeName : style
        }];
}
static NSString *elapsedTime(NSTimeInterval start, NSTimeInterval now) {
    if (start <= 0)
        return @"";
    long sec = (long)MAX(0, now - start);
    if (sec < 60)
        return [NSString stringWithFormat:@"%ld 秒", sec];
    if (sec >= 3600)
        return [NSString stringWithFormat:@"%ld 时", sec / 3600];
    return [NSString stringWithFormat:@"%ld:%02ld", sec / 60, sec % 60];
}
static void rounded(NSRect rect, CGFloat radius, NSColor *color) {
    [color setFill];
    [[NSBezierPath bezierPathWithRoundedRect:rect xRadius:radius yRadius:radius] fill];
}
static NSString *amount(id value) {
    if (![value isKindOfClass:NSNumber.class])
        return @"—";
    double usd = [value doubleValue];
    if (usd == 0)
        return @"$0.00";
    if (usd < .00001)
        return @"<$0.00001";
    return [NSString stringWithFormat:usd < 1 ? @"$%.5f" : @"$%.3f", usd];
}

@interface DEPanel : NSPanel
@end
@implementation DEPanel
- (BOOL)canBecomeKeyWindow {
    return YES;
}
- (BOOL)canBecomeMainWindow {
    return NO;
}
@end

@interface DEHud : NSView
@property(strong) NSDictionary *info, *config;
@property(strong) NSString *url, *message;
@property(strong) NSTextField *address;
@property(strong) NSSecureTextField *secret;
@property(strong) NSView *form;
@property(strong) NSPopUpButton *goal, *effort, *limit, *requests, *explore, *budget;
@property(strong) NSButton *solo, *leveling, *autoAdvance, *saveButton, *remember;
@property BOOL expanded, compact, hasKey, pending, stored, confirmClear;

- (void)refresh;
- (void)setSizeForMode;
@end

@implementation DEHud
- (BOOL)isFlipped {
    return YES;
}
- (BOOL)acceptsFirstMouse:(NSEvent *)event {
    return YES;
}
- (BOOL)acceptsFirstResponder {
    return YES;
}
- (void)drawRect:(NSRect)dirty {
    NSColor *bright = ink(0xF8F4E8), *muted = ink(0xBEC5C4), *amber = ink(0xF6B875);
    NSColor *accent = enabled ? ink(0x75E3C4) : amber;
    CGFloat width = self.bounds.size.width;
    rounded(self.bounds, 11, ink(0x11191F, .97));
    NSBezierPath *frame =
        [NSBezierPath bezierPathWithRoundedRect:NSInsetRect(self.bounds, .5, .5) xRadius:11 yRadius:11];
    [ink(0x9EB5B9, .38) setStroke];
    [frame stroke];
    rounded(NSMakeRect(11, self.compact ? 10 : 14, 7, 7), 3.5, accent);
    if (self.compact) {
        drawString(@"AI  ›", NSMakeRect(24, 5, 34, 19), 12, bright, false, NSFontWeightBold);
        return;
    }
    bool locked = [self.info[@"lock"] boolValue] && self.message.length && !self.expanded;
    NSString *phase = enabled ? (self.info[@"phase"] ?: @"运行中")
                              : (!self.hasKey ? @"待配置" : (locked ? self.message : @"已暂停"));
    if (enabled &&
        ([phase isEqual:@"已暂停"] || [phase isEqual:@"待命"] || [self.info[@"lock"] boolValue]))
        phase = @"启动中";
    drawString(@"AI", NSMakeRect(24, 8, 24, 18), 13, bright, false, NSFontWeightBold);
    drawString(phase, NSMakeRect(46, 9, width - 159, 18), 11.5, accent);
    NSRect toggle = NSMakeRect(width - 109, 6, 48, 22);
    rounded(toggle, 7, enabled ? ink(0x244940) : ink(0x513B28));
    drawString(self.expanded ? @"收起" : (enabled ? @"暂停" : @"开启"),
               NSMakeRect(width - 97, 9, 32, 18), 11.5, accent, false, NSFontWeightSemibold);
    NSImage *gear = [NSImage imageWithSystemSymbolName:self.expanded ? @"xmark" : @"gearshape"
                              accessibilityDescription:@"设置"];
    if (@available(macOS 12.0, *)) {
        gear = [gear imageWithSymbolConfiguration:[NSImageSymbolConfiguration
                                                      configurationWithHierarchicalColor:muted]];
    }
    [gear drawInRect:NSMakeRect(width - 50, 9, 16, 16)
              fromRect:NSZeroRect
             operation:NSCompositingOperationSourceOver
              fraction:.94
        respectFlipped:YES
                 hints:nil];
    rounded(NSMakeRect(width - 23, 16, 12, 1.8), .8, muted);
    drawString(@"本局", NSMakeRect(11, 33, 30, 17), 11, muted);
    NSString *cost = amount(self.info[@"usd"]);
    if ([self.info[@"partial"] boolValue] && ![cost isEqual:@"—"])
        cost = [cost stringByAppendingString:@"*"];
    drawString(cost, NSMakeRect(41, 32, 92, 19), 12, bright, true);
    rounded(NSMakeRect(135, 34, 1, 12), 0, ink(0x627880, .6));
    drawString(@"完成", NSMakeRect(145, 33, 29, 17), 11, muted);
    NSString *steps = [NSString stringWithFormat:@"%ld 步", (long)[self.info[@"steps"] integerValue]];
    drawString(steps, NSMakeRect(174, 32, 49, 19), 12, bright, true);
    if (!self.expanded) {
        drawString(@"目标", NSMakeRect(11, 51, 30, 17), 10.5, ink(0x99ABAD));
        NSString *plan = self.info[@"wikiPlan"];
        NSString *objective = plan.length ? plan : (self.info[@"objective"] ?: @"根据线索推进案件");
        drawString(objective, NSMakeRect(41, 50, width - 94, 18), 11.5, bright);
        rounded(NSMakeRect(width - 48, 50, 38, 19), 5, ink(0x324C4A));
        drawString(@"规划", NSMakeRect(width - 42, 51, 28, 17), 10.5, accent);
        drawString(@"当前", NSMakeRect(11, 70, 30, 17), 10.5, ink(0x99ABAD));
        NSString *current = self.info[@"current"] ?: @"正在读取游戏状态";
        NSTimeInterval since = [self.info[@"since"] doubleValue];
        NSTimeInterval now = NSDate.date.timeIntervalSince1970;
        if (!enabled) {
            since = 0;
            if (!self.hasKey)
                current = @"点齿轮填写 API 地址和密钥";
            else if (!locked)
                current = @"已停止操作，点开启继续";
        } else if ([phase isEqual:@"启动中"]) {
            since = 0;
            current = @"正在读取游戏状态";
        } else if ([phase isEqual:@"等移动"] && since > 0 && now - since >= 10 &&
                   [current isEqual:@"游戏暂未允许角色移动"]) {
            current = @"等待放行，可手动试走";
        }
        NSString *elapsed = elapsedTime(since, now);
        NSColor *live = enabled && ![phase hasPrefix:@"等"] ? accent : amber;
        drawString(current, NSMakeRect(41, 69, width - (elapsed.length ? 88 : 51), 18), 11, live);
        if (elapsed.length)
            drawString(elapsed, NSMakeRect(width - 45, 69, 41, 17), 11, muted, true);
    }
    NSString *activity = self.expanded ? self.info[@"detail"] : self.info[@"summary"];
    if (!self.expanded)
        drawString(@"近况", NSMakeRect(11, 89, 30, 17), 10.5, ink(0x99ABAD));
    drawString(activity ?: @"等待游戏进展。",
               self.expanded ? NSMakeRect(11, 54, width - 20, 18) : NSMakeRect(41, 88, width - 51, 18),
               11, ink(0xC6D6D5));
    if (self.expanded) {
        rounded(NSMakeRect(12, 82, width - 24, 1), 0, ink(0x485659, .7));
        NSString *summary = [NSString stringWithFormat:@"本局请求 %ld 次    记忆 %ld 条    最近调用 %@",
                                                       (long)[self.info[@"calls"] integerValue],
                                                       (long)[self.info[@"memories"] integerValue],
                                                       amount(self.info[@"lastUSD"])];
        drawString(summary, NSMakeRect(16, 91, width - 25, 17), 11, muted);
        drawString(@"glm-5.3-flash", NSMakeRect(16, 114, 180, 20), 13, bright, false, NSFontWeightBold);

        drawString(self.message ?: @"应用后保持暂停，点「开启」继续", NSMakeRect(16, 440, 300, 19), 11,
                   amber);
    }
}
- (void)setSizeForMode {
    CGFloat w = self.compact ? 55 : (self.expanded ? 316 : 228);
    CGFloat h = self.compact ? 27 : (self.expanded ? 505 : panelHeight);
    NSRect frame = self.window.frame;
    NSRect parent = self.window.parentWindow.contentLayoutRect;
    if (self.window.parentWindow)
        parent = [self.window.parentWindow convertRectToScreen:parent];
    NSRect target = NSMakeRect(frame.origin.x, NSMaxY(frame) - h, w, h);
    if (parent.size.width > 0) {
        target.origin.x = MAX(NSMinX(parent) + 4, MIN(NSMaxX(parent) - w - 4, target.origin.x));
        target.origin.y = MAX(NSMinY(parent) + 4, MIN(NSMaxY(parent) - h - 4, target.origin.y));
    }
    [self.window setFrame:target display:YES];
    self.form.hidden = !self.expanded;
    self.needsDisplay = YES;
}
- (void)label:(NSString *)title y:(CGFloat)y {
    NSTextField *label = [NSTextField labelWithString:title];
    label.frame = NSMakeRect(0, y, 94, 21);
    label.font = [NSFont systemFontOfSize:12 weight:NSFontWeightMedium];
    label.textColor = ink(0xCCD5D5);
    [self.form addSubview:label];
}
- (NSPopUpButton *)popup:(NSString *)title
                       y:(CGFloat)y
                  titles:(NSArray *)titles
                  values:(NSArray *)values
                selected:(id)selected {
    [self label:title y:y];
    NSPopUpButton *p = [[NSPopUpButton alloc] initWithFrame:NSMakeRect(92, y - 2, 192, 26) pullsDown:NO];
    p.font = [NSFont systemFontOfSize:12];
    for (NSUInteger i = 0; i < values.count; i++) {
        [p addItemWithTitle:titles[i]];
        p.lastItem.representedObject = values[i];
    }
    NSInteger i = [values indexOfObject:selected];
    if (i == NSNotFound) {
        [p addItemWithTitle:[selected description]];
        p.lastItem.representedObject = selected;
        i = values.count;
    }
    [p selectItemAtIndex:i];
    [self.form addSubview:p];
    return p;
}
- (void)openForm {
    setRunning(false);
    self.message = nil;
    self.expanded = YES;
    self.compact = NO;
    [self.form removeFromSuperview];
    self.confirmClear = NO;
    [self.remember removeFromSuperview];
    self.remember = [NSButton checkboxWithTitle:@"保存到钥匙串" target:nil action:nil];
    self.remember.frame = NSMakeRect(167, 109, 134, 25);
    self.remember.state = self.stored ? NSControlStateValueOn : NSControlStateValueOff;
    self.remember.toolTip = @"仅用于智谱官方接口。更新需重新输入。要删除已保存的 Key，点清除密钥。";
    [self addSubview:self.remember];
    [self setSizeForMode];
    self.form = [[NSView alloc] initWithFrame:NSMakeRect(16, 139, 284, 356)];
    [self addSubview:self.form];
    [self label:@"API 地址" y:334];
    self.address = [[NSTextField alloc] initWithFrame:NSMakeRect(0, 306, 284, 25)];
    NSString *suffix = @"/chat/completions";
    self.address.stringValue=[self.url hasSuffix:suffix]?[self.url substringToIndex:self.url.length-suffix.length]:self.url?:@"";
    self.address.editable = ![self.info[@"calls"] integerValue];
    self.address.font = [NSFont systemFontOfSize:11];
    self.address.bezelStyle = NSTextFieldRoundedBezel;

    self.address.toolTip = @"仅 HTTPS。更换地址必须重输 Key，发出首个请求后锁定地址。";
    [self.form addSubview:self.address];
    [self label:@"API Key" y:275];
    self.secret = [[NSSecureTextField alloc] initWithFrame:NSMakeRect(92, 274, 192, 25)];
    self.secret.placeholderString =
        self.stored ? @"钥匙串已填，留空保留" : (self.hasKey ? @"本次已填，留空保留" : @"输入后点应用");
    self.secret.font = [NSFont systemFontOfSize:12];
    self.secret.bezelStyle = NSTextFieldRoundedBezel;
    [self.form addSubview:self.secret];
    self.goal = [self popup:@"目标偏好"
                          y:244
                     titles:@[ @"启动时的目标", @"收集线索", @"稳妥推进", @"和平交流" ]
                     values:@[ @"default", @"clues", @"safe", @"talk" ]
                   selected:self.config[@"goal"]];
    self.effort = [self popup:@"思考强度"
                            y:216
                       titles:@[ @"低 · low", @"中 · high", @"最高 · max" ]
                       values:@[ @"low", @"high", @"max" ]
                     selected:self.config[@"effort"]];
    self.explore = [self popup:@"任务导航"
                             y:188
                        titles:@[ @"关闭", @"1 次", @"2 次", @"3 次", @"5 次", @"10 次", @"无限" ]
                        values:@[ @0, @1, @2, @3, @5, @10, @"unlimited" ]
                      selected:self.config[@"explore"]];
    self.requests = [self popup:@"请求上限"
                              y:160
                         titles:@[ @"5 次", @"10 次", @"15 次", @"30 次", @"60 次", @"100 次", @"无限" ]
                         values:@[ @5, @10, @15, @30, @60, @100, @"unlimited" ]
                       selected:self.config[@"requests"]];
    self.limit = [self popup:@"操作上限"
                           y:132
                      titles:@[ @"15 步", @"30 步", @"60 步", @"100 步", @"200 步", @"300 步", @"无限" ]
                      values:@[ @15, @30, @60, @100, @200, @300, @"unlimited" ]
                    selected:self.config[@"limit"]];
    self.budget =
        [self popup:@"美元停止线"
                   y:104
              titles:@[ @"$0.001", @"$0.005", @"$0.01", @"$0.05", @"$0.10", @"$0.50", @"$1.00", @"无限" ]
              values:@[ @0.001, @0.005, @0.01, @0.05, @0.10, @0.50, @1.0, @"unlimited" ]
            selected:self.config[@"budget"]];
    self.budget.enabled = [self.config[@"priced"] boolValue] &&
                          [self.url isEqual:@"https://open.bigmodel.cn/api/paas/v4/chat/completions"];
    if (!self.budget.enabled) {
        [self.budget removeAllItems];
        [self.budget addItemWithTitle:@"自定义计价未知"];
        self.budget.lastItem.representedObject = self.config[@"budget"];
    }
    self.solo = [NSButton checkboxWithTitle:@"自动选唯一的普通回答" target:nil action:nil];
    self.solo.frame = NSMakeRect(0, 77, 181, 22);
    self.leveling = [NSButton checkboxWithTitle:@"自动加点" target:nil action:nil];
    self.leveling.frame = NSMakeRect(186, 77, 102, 22);
    self.leveling.state =
        [self.config[@"leveling"] boolValue] ? NSControlStateValueOn : NSControlStateValueOff;
    self.leveling.toolTip = @"仅在助手开启且角色能自由行动时使用已有技能点。";
    [self.form addSubview:self.leveling];
    self.solo.state = [self.config[@"solo"] boolValue] ? NSControlStateValueOn : NSControlStateValueOff;
    [self.form addSubview:self.solo];
    self.autoAdvance =
        [NSButton checkboxWithTitle:@"等待点击时自动补一次「继续」" target:nil action:nil];
    self.autoAdvance.frame = NSMakeRect(0, 55, 280, 22);
    self.autoAdvance.state =
        [self.config[@"advance"] boolValue] ? NSControlStateValueOn : NSControlStateValueOff;
    self.autoAdvance.toolTip = @"只处理游戏明确等待继续的画面，不点击任意位置。";
    [self.form addSubview:self.autoAdvance];
    self.saveButton = [NSButton buttonWithTitle:@"应用设置" target:self action:@selector(apply:)];
    self.saveButton.frame = NSMakeRect(161, 0, 124, 30);
    [self.form addSubview:self.saveButton];
    NSButton *clear = [NSButton buttonWithTitle:@"清除密钥" target:self action:@selector(clearKey:)];
    clear.frame = NSMakeRect(0, 0, 106, 30);
    [self.form addSubview:clear];
    [self.window makeKeyWindow];
    if (!self.hasKey)
        [self.window makeFirstResponder:self.secret];
}
- (void)closeForm {
    self.confirmClear = NO;
    [self.remember removeFromSuperview];
    self.secret.stringValue = @"";
    [self.window makeFirstResponder:nil];
    self.expanded = NO;
    [self setSizeForMode];
    [self.window.parentWindow makeKeyWindow];
}
- (void)apply:(id)sender {
    if (self.pending || controlFD < 0)
        return;
    NSString *url = [self.address.stringValue
        stringByTrimmingCharactersInSet:NSCharacterSet.whitespaceAndNewlineCharacterSet];
    if ([url hasSuffix:@"/"])
        url = [url substringToIndex:url.length - 1];
    if (![url hasSuffix:@"/chat/completions"])
        url = [url stringByAppendingString:@"/chat/completions"];
    NSString *key = self.secret.stringValue;
    if (!key.length && (!self.hasKey || ![url isEqual:self.url])) {
        self.message = @"请为此地址输入 API Key";
        self.needsDisplay = YES;
        return;
    }
    NSDictionary *settings = @{
        @"goal" : self.goal.selectedItem.representedObject,
        @"effort" : self.effort.selectedItem.representedObject,
        @"explore" : self.explore.selectedItem.representedObject,
        @"limit" : self.limit.selectedItem.representedObject,
        @"requests" : self.requests.selectedItem.representedObject,
        @"budget" : self.budget.selectedItem.representedObject,
        @"solo" : @(self.solo.state == NSControlStateValueOn),
        @"leveling" : @(self.leveling.state == NSControlStateValueOn),
        @"advance" : @(self.autoAdvance.state == NSControlStateValueOn),
        @"priced" : self.config[@"priced"]
    };
    self.confirmClear = NO;
    BOOL remember = self.remember.state == NSControlStateValueOn;
    if (self.stored && !remember && !key.length) {
        self.message = @"要移除已存 Key，请点「清除密钥」";
        self.needsDisplay = YES;
        return;
    }
    if (remember && ![url isEqual:@"https://open.bigmodel.cn/api/paas/v4/chat/completions"]) {
        self.message = @"其他地址请取消「保存到钥匙串」";
        self.needsDisplay = YES;
        return;
    }
    [self send:@{@"settings" : settings, @"url" : url, @"key" : key, @"remember" : @(remember)}];
}
- (void)clearKey:(id)sender {
    if (self.pending)
        return;
    if (self.stored && !self.confirmClear) {
        self.confirmClear = YES;
        self.message = @"再点一次清除，删除钥匙串中的此密钥";
        self.needsDisplay = YES;
        return;
    }
    self.confirmClear = NO;
    [self send:@{@"settings" : self.config, @"url" : self.url, @"clear" : @YES}];
}
- (void)send:(NSDictionary *)packet {
    NSData *bytes = [NSJSONSerialization dataWithJSONObject:packet options:0 error:nil];
    if (controlFD >= 0 && bytes.length < 8192 &&
        send(controlFD, bytes.bytes, bytes.length, MSG_DONTWAIT) == (ssize_t)bytes.length) {
        self.pending = YES;
        self.message = @"等待助手确认…";
    } else
        self.message = @"未发送，请检查连接和输入";
    self.secret.stringValue = @"";
    self.needsDisplay = YES;
}
- (void)refresh {
    NSDictionary *info = readJSON(@"hud");
    if (info && ![self.info isEqual:info]) {
        self.info = info;
        NSMutableString *tip =
            [NSMutableString stringWithFormat:@"目标  %@\n当前  %@\n近况  %@", info[@"objective"] ?: @"",
                                              info[@"current"] ?: @"", info[@"detail"] ?: @""];
        if ([info[@"wikiPlan"] length])
            [tip appendFormat:@"\n规划  %@", info[@"wikiPlan"]];
        NSArray *actions = info[@"lastActions"];
        if (actions.count) {
            [tip appendString:@"\n\n最近完成"];
            NSInteger number = [info[@"steps"] integerValue] - actions.count;
            for (NSString *entry in actions)
                [tip appendFormat:@"\n%ld  %@", (long)++number, entry];
        }
        NSDictionary *cache = info[@"recentCache"];
        if ([cache[@"recentPct"] isKindOfClass:NSNumber.class])
            [tip appendFormat:@"\n\n近期输入缓存命中 %.1f%%（%ld/%ld 次有数据）",
                              [cache[@"recentPct"] doubleValue], (long)[cache[@"covered"] integerValue],
                              (long)[cache[@"window"] integerValue]];
        [tip appendString:@"\n拖动左侧移动 · ⌘⇧A 找回面板 · 金额为美元估算"];
        self.toolTip = tip;

        if ([info[@"lock"] boolValue] && enabled) {
            setRunning(false);
            self.message = info[@"phase"];
        }
        self.needsDisplay = YES;
    }
    if (enabled && !self.compact && !self.expanded && [self.info[@"since"] doubleValue] > 0)
        self.needsDisplay = YES;
    if (self.pending && controlFD >= 0) {
        char ack[32] = {};
        if (recv(controlFD, ack, 31, MSG_DONTWAIT) > 0) {
            self.pending = NO;
            if (!strcmp(ack, "plan")) {
                self.message = nil;
            } else if (!strcmp(ack, "ok") || !strcmp(ack, "empty")) {
                self.hasKey = !strcmp(ack, "ok");
                NSDictionary *c = readJSON(@"config");
                if (c) {
                    self.config = c[@"settings"];
                    self.stored = [c[@"stored"] boolValue];
                    self.url = c[@"url"];
                }
                self.message = nil;
                [self closeForm];
            } else
                self.message = !strcmp(ack, "keychain") ? @"钥匙串未授权，请检查或取消保存"
                               : !strcmp(ack, "locked") ? @"本局已请求，重启后可换地址"
                                                        : @"无效配置，请检查 HTTPS 地址和 Key";
            self.needsDisplay = YES;
        }
    }
    if (!NSEqualRects(self.window.frame, NSZeroRect) && !self.window.visible &&
        self.window.parentWindow.visible && NSApp.active)
        [self.window orderFront:nil];
}
- (void)mouseDown:(NSEvent *)e {
    NSPoint p = [self convertPoint:e.locationInWindow fromView:nil];
    CGFloat right = self.bounds.size.width - p.x;
    if (self.pending)
        return;
    if (self.compact) {
        self.compact = NO;
        [self setSizeForMode];
        return;
    }
    if (p.y < 30 && right < 30) {
        if (self.expanded)
            [self closeForm];
        self.compact = YES;
        [self setSizeForMode];
        return;
    }
    if (p.y < 30 && right < 59) {
        if (self.expanded)
            [self closeForm];
        else
            [self openForm];
        return;
    }
    if (p.y < 30 && right < 112) {
        if (self.expanded)
            [self closeForm];
        else if (!self.hasKey)
            [self openForm];
        else {
            self.message = nil;
            setRunning(!enabled);
            self.needsDisplay = YES;
        }
        return;
    }
    if (!self.expanded && p.y >= 50 && p.y < 69 && right >= 10 && right <= 48) {
        [self send:@{@"command" : @"wiki_plan"}];
        return;
    }
    if (p.y < panelHeight)
        [self.window performWindowDragWithEvent:e];
}
@end

static DEHud *hudView;
static id panelShortcut;
static void pinHUD(NSWindow *host, bool reset) {
    NSRect box = [host convertRectToScreen:host.contentLayoutRect];
    if (host.screen)
        box = NSIntersectionRect(box, host.screen.frame);
    if (NSIsEmptyRect(box))
        return;
    if (hudWindow.parentWindow != host) {
        [hudWindow.parentWindow removeChildWindow:hudWindow];
        [host addChildWindow:hudWindow ordered:NSWindowAbove];
        reset = true;
    }
    if (reset || !NSContainsRect(box, hudWindow.frame)) {
        [hudWindow setFrameTopLeftPoint:NSMakePoint(NSMinX(box) + 16, NSMaxY(box) - 18)];
    }
    if (hudWindow.level != host.level)
        hudWindow.level = host.level;
    if (reset || !hudWindow.visible ||
        (NSApp.active && !(hudWindow.occlusionState & NSWindowOcclusionStateVisible))) {
        [hudWindow orderWindow:NSWindowAbove relativeTo:host.windowNumber];
        [hudWindow displayIfNeeded];
    }
    if (getenv("DE_TRIAL_SAVES")) {
        NSDictionary *health = @{
            @"attached" : @(hudWindow.parentWindow == host),
            @"paused" : @(!enabled),
            @"width" : @(hudWindow.frame.size.width),
            @"height" : @(hudWindow.frame.size.height),
            @"canType" : @(hudWindow.canBecomeKeyWindow),
            @"hasKey" : @(hudView.hasKey),
            @"visible" : @(hudWindow.visible),
            @"inBounds" : @(NSContainsRect(box, hudWindow.frame)),
            @"onSpace" : @(hudWindow.onActiveSpace),
            @"foreground" : @(NSApp.active),
            @"shown" : @((hudWindow.occlusionState & NSWindowOcclusionStateVisible) != 0),
            @"host" : @(host.windowNumber),
            @"panel" : @(hudWindow.windowNumber)
        };
        static NSDictionary *lastHealth;
        if (![health isEqual:lastHealth]) {
            lastHealth = health;
            [[NSJSONSerialization dataWithJSONObject:health options:0 error:nil]
                writeToFile:path(@"panel-health")
                 atomically:YES];
        }
    }
}
static void ensureHUD() {
    if (controlFD < 0)
        return;
    NSWindow *parent = nil;
    for (NSWindow *w in NSApp.windows)
        if (w != hudWindow && w.visible && w.contentView && w.frame.size.width > 480 &&
            w.frame.size.height > 350 && (!parent || parent.frame.size.width < w.frame.size.width))
            parent = w;
    if (!parent) {
        [hudWindow orderOut:nil];
        return;
    }
    if (hudWindow) {
        [hudView refresh];
        pinHUD(parent, false);
        return;
    }
    NSDictionary *config = readJSON(@"config");
    if (!config)
        return;
    NSRect box = [parent convertRectToScreen:parent.contentLayoutRect];
    NSRect rect = NSMakeRect(NSMinX(box) + 14, NSMaxY(box) - 14 - panelHeight, 228, panelHeight);
    hudWindow = [[DEPanel alloc]
        initWithContentRect:rect
                  styleMask:NSWindowStyleMaskBorderless | NSWindowStyleMaskNonactivatingPanel
                    backing:NSBackingStoreBuffered
                      defer:NO];
    hudWindow.title = @"Disco AI";
    hudWindow.opaque = NO;
    hudWindow.hasShadow = YES;
    hudWindow.releasedWhenClosed = NO;
    hudWindow.hidesOnDeactivate = NO;
    hudWindow.backgroundColor = NSColor.clearColor;
    hudWindow.collectionBehavior =
        NSWindowCollectionBehaviorFullScreenAuxiliary | NSWindowCollectionBehaviorIgnoresCycle;
    hudWindow.appearance = [NSAppearance appearanceNamed:NSAppearanceNameDarkAqua];
    hudView = [[DEHud alloc] initWithFrame:NSMakeRect(0, 0, 228, panelHeight)];
    hudView.config = config[@"settings"];
    hudView.url = config[@"url"];
    hudView.hasKey = [config[@"hasKey"] boolValue];
    hudView.stored = [config[@"stored"] boolValue];
    hudView.toolTip = @"拖动左侧移动 · 齿轮设置 · 横线折叠。金额以美元估算，* 表示用量不完整。";
    hudWindow.contentView = hudView;
    [hudView refresh];
    pinHUD(parent, true);
    panelShortcut = [NSEvent
        addLocalMonitorForEventsMatchingMask:NSEventMaskKeyDown
                                     handler:^NSEvent *(NSEvent *event) {
                                       if ((event.modifierFlags &
                                            (NSEventModifierFlagCommand | NSEventModifierFlagShift)) ==
                                               (NSEventModifierFlagCommand | NSEventModifierFlagShift) &&
                                           [event.charactersIgnoringModifiers.lowercaseString
                                               isEqual:@"a"]) {
                                           hudView.compact = NO;
                                           [hudView setSizeForMode];
                                           if (hudWindow.parentWindow)
                                               pinHUD(hudWindow.parentWindow, true);
                                           return nil;
                                       }
                                       return event;
                                     }];
}
