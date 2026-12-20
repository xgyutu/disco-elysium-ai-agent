#import <AppKit/AppKit.h>
#include <dlfcn.h>
#include <unistd.h>
#include <map>
using P = void*;
using S = const char*;
static P lib;
static NSString *folder;
static bool armed;
static NSString *path(NSString *file){return [folder stringByAppendingPathComponent:file];}
static P require(P p,S name){if(!p) throw name; return p;}
#define API(n,r,...) static auto n=(r(*)(__VA_ARGS__))require(dlsym(lib,"il2cpp_" #n),#n)
static P klass(S ns,S name){
    API(domain_get,P,void);
    API(domain_get_assemblies,P*,P,size_t*);
    API(assembly_get_image,P,P);
    API(class_from_name,P,P,S,S);
    size_t count=0;
    P *all=domain_get_assemblies(domain_get(),&count);
    for(size_t i=0;i<count;i++)
        if(P c=class_from_name(assembly_get_image(all[i]),ns,name)) return c;
    throw name;
}
static P typeOf(P c){
    API(class_get_type,P,P);
    API(type_get_object,P,P);
    return require(type_get_object(class_get_type(c)),"Type");
}
static P cls(P obj){
    API(object_get_class,P,P);
    return object_get_class(require(obj,"null object"));
}
static P call(P obj,S name,P owner=nullptr,P type=nullptr){
    API(class_get_method_from_name,P,P,S,int);
    API(runtime_invoke,P,P,P,P*,P*);
    API(method_get_param,P,P,uint32_t);
    API(class_from_type,P,P);
    P m=require(class_get_method_from_name(owner?owner:cls(obj),name,type?1:0),name);
    if(type && class_from_type(method_get_param(m,0))!=klass("System","Type")) throw name;
    P err=nullptr;
    P result=runtime_invoke(m,obj,type?&type:nullptr,&err);
    if(err) throw name;
    return result;
}
static P field(P obj,S name){
    if(!obj)return nullptr;
    API(class_get_field_from_name,P,P,S);
    API(field_get_value_object,P,P,P);
    return field_get_value_object(require(class_get_field_from_name(cls(obj),name),name),obj);
}
template<class T> static T value(P obj,S expected){
    API(object_unbox,P,P);
    if(cls(obj)!=klass("System",expected))throw expected;
    return *(T*)object_unbox(obj);
}
static NSString *str(P obj){
    if(!obj)return @"";
    API(string_chars,const unichar*,P);
    API(string_length,int,P);
    if(cls(obj)!=klass("System","String"))throw "String";
    return [NSString stringWithCharacters:string_chars(obj) length:string_length(obj)];
}
static NSDictionary *snapshot(std::map<int,P>& buttons){
    static P manager=klass("PixelCrushers.DialogueSystem","DialogueManager");
    if(!NSApp.active || !value<bool>(call(nullptr,"get_hasInstance",manager),"Boolean") ||
       !value<bool>(call(nullptr,"get_isConversationActive",manager),"Boolean"))
        return @{@"status":@"idle"};
    P sub=field(call(nullptr,"get_currentConversationState",manager),"subtitle");
    P entry=field(sub,"dialogueEntry"), fmt=field(sub,"formattedText"), who=field(sub,"speakerInfo");
    if(!entry || !fmt)return @{@"status":@"waiting"};
    static P unity=klass("UnityEngine","Object"), component=klass("UnityEngine","Component");
    static P button=klass("UnityEngine.UI","Button");
    API(array_length,uint32_t,P);
    API(array_object_header_size,uint32_t,void);
    NSMutableArray *options=[NSMutableArray array];
    for(S name: {"SunshineResponseButton","SunshineContinueButton"}){
        bool next=!strcmp(name,"SunshineContinueButton");
        P arr=require(call(nullptr,"FindObjectsOfType",unity,typeOf(klass("",name))),name);
        auto count=array_length(arr);
        if(count>256)throw "unexpected button count";
        P *items=(P*)((char*)arr+array_object_header_size());
        for(unsigned j=0;j<count;j++){
            P item=items[j];
            if(!item || !value<bool>(call(item,"get_isActiveAndEnabled"),"Boolean"))continue;
            P b=next?field(item,"buttonComponent"):call(item,"GetComponent",component,typeOf(button));
            if(!b || !value<bool>(call(b,"get_isActiveAndEnabled"),"Boolean") ||
               !value<bool>(call(b,"IsInteractable"),"Boolean"))continue;
            NSString *label=next?@"继续":str(call(item,"get_GetCleanText"));
            if(!label.length)continue;
            int key=value<int>(call(b,"GetInstanceID"),"Int32");
            buttons[key]=b;
            [options addObject:@{@"id":@(key),@"text":label,@"continue":@(next)}];
        }
        if(options.count)break;
    }
    [options sortUsingDescriptors:@[[NSSortDescriptor sortDescriptorWithKey:@"id" ascending:YES]]];
    return @{@"status":@"dialogue",@"speaker":who?str(call(who,"get_Name")):@"",
        @"line":str(call(fmt,"get_text")),@"options":options,
        @"conversation":@(value<int>(field(entry,"conversationID"),"Int32")),
        @"node":@(value<int>(field(entry,"id"),"Int32"))};
}
static void publish(NSDictionary *state){
    [[NSJSONSerialization dataWithJSONObject:state options:0 error:nil]
        writeToFile:path(@"state") atomically:YES];
}
static void tick(){
    static NSDictionary *last;
    static NSString *token;
    static bool consumed;
    if(!lib)lib=dlopen(NSBundle.mainBundle.privateFrameworksPath.UTF8String ?
        [NSBundle.mainBundle.privateFrameworksPath stringByAppendingPathComponent:@"GameAssembly.dylib"].fileSystemRepresentation : "",RTLD_NOLOAD|RTLD_NOW);
    if(!lib)return;
    API(thread_current,P,void);
    if(!thread_current())return;
    std::map<int,P> buttons;
    NSDictionary *now=snapshot(buttons);
    if(![now isEqual:last]){
        last=now;
        token=NSUUID.UUID.UUIDString;
        consumed=false;
        NSMutableDictionary *out=[now mutableCopy];
        out[@"token"]=token;
        publish(out);
        return;
    }
    if(!armed || consumed || !NSApp.active)return;
    NSData *raw=[NSData dataWithContentsOfFile:path(@"action")];
    if(!raw)return;
    unlink(path(@"action").fileSystemRepresentation);
    NSDictionary *a=[NSJSONSerialization JSONObjectWithData:raw options:0 error:nil];
    if(![a isKindOfClass:NSDictionary.class] || ![token isEqual:a[@"token"]] ||
       ![a[@"id"] isKindOfClass:NSNumber.class])return;
    auto it=buttons.find([a[@"id"] intValue]);
    if(it==buttons.end())return;
    consumed=true;
    call(it->second,"Press",klass("UnityEngine.UI","Button"));
}
__attribute__((constructor)) static void start(){
    if(!getenv("DE_SESSION") || strcmp(getprogname(),"Disco Elysium"))return;
    @autoreleasepool {
        folder=[NSString stringWithUTF8String:getenv("DE_SESSION")];
        armed=getenv("DE_AUTO")!=nullptr;
        unsetenv("DYLD_INSERT_LIBRARIES");
        dispatch_async(dispatch_get_main_queue(), ^{
            [NSTimer scheduledTimerWithTimeInterval:0.6 repeats:YES block:^(NSTimer *t){
                if(access(folder.fileSystemRepresentation,F_OK)){[t invalidate];return;}
                try{tick();}catch(S why){
                    publish(@{@"status":@"error",@"detail":@(why)});
                    [t invalidate];
                }
            }];
        });
    }
}
