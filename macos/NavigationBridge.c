/* WebKit's navigation completion block stays entirely in Objective-C/C.
 * Some WebKit builds supply no block signature to PyObjC. Calling that block
 * through Python aborts the application. The native ABI has the exact type.
 */
#include <string.h>
#include <stddef.h>
#include <sys/stat.h>
static char allowed_path[4096];

int AudioMp3SetNavigationPath(const char *path) {
    if(!path || strlen(path)>=sizeof(allowed_path))return 0;
    strcpy(allowed_path,path);return 1;
}
int AudioMp3NavigationPolicy(int is_file,const char *absolute,const char *path) {
    if(absolute && !strcmp(absolute,"about:blank"))return 1;
    if(!is_file || !path || !allowed_path[0])return 0;
    if(!strcmp(path,allowed_path))return 1;
    /* HFS+ can expose the same accented name in NFC and NFD forms. */
    struct stat actual,expected;
    return !stat(path,&actual) && !stat(allowed_path,&expected) && actual.st_dev==expected.st_dev && actual.st_ino==expected.st_ino;
}
#ifndef AUDIO_POLICY_TEST
// Public Objective-C runtime entry points. Cocoa is already loaded by PyObjC.
typedef void *Obj;
typedef void *Sel;
typedef void *Cls;
extern Cls objc_getClass(const char *);
extern Cls objc_allocateClassPair(Cls,const char *,size_t);
extern void objc_registerClassPair(Cls);
extern Sel sel_registerName(const char *);
extern unsigned char class_addMethod(Cls,Sel,void (*)(void),const char *);
extern void *objc_getProtocol(const char *);
extern unsigned char class_addProtocol(Cls,void *);
extern void objc_msgSend(void);
static Obj object_message(Obj object,const char *selector) {
    return ((Obj(*)(Obj,Sel))objc_msgSend)(object,sel_registerName(selector));
}
static const char *utf8_message(Obj object) {
    return ((const char *(*)(Obj,Sel))objc_msgSend)(object,sel_registerName("UTF8String"));
}
typedef void (^PolicyAnswer)(long);
static void decide_navigation(Obj self,Sel selector,Obj web,Obj action,PolicyAnswer answer) {
    (void)self;(void)selector;(void)web;
    Obj request=object_message(action,"request");
    Obj url=object_message(request,"URL");
    unsigned char is_file=((unsigned char(*)(Obj,Sel))objc_msgSend)(url,sel_registerName("isFileURL"));
    const char *absolute=utf8_message(object_message(url,"absoluteString"));
    const char *path=is_file?utf8_message(object_message(url,"path")):NULL;
    long policy=AudioMp3NavigationPolicy(is_file,absolute,path)?1:0;
    answer(policy); // Exactly once, with WKNavigationActionPolicy / NSInteger.
}
int AudioMp3RegisterNavigation(void) {
    const char *name="AudioMp3NativeNavigation";
    if(objc_getClass(name))return 1;
    Cls base=objc_getClass("NSObject");if(!base)return 0;
    Cls cls=objc_allocateClassPair(base,name,0);if(!cls)return 0;
    if(!class_addMethod(cls,sel_registerName("webView:decidePolicyForNavigationAction:decisionHandler:"),(void(*)(void))decide_navigation,"v@:@@@?"))return 0;
    void *protocol=objc_getProtocol("WKNavigationDelegate");if(protocol)class_addProtocol(cls,protocol);
    objc_registerClassPair(cls);return 1;
}
#endif
