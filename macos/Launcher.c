/* Native bootstrap links only libSystem. Python is loaded after logging and
   checks are available, so a missing library cannot fail before main(). */
#include <Python.h>
#include <dlfcn.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>
#include <stdlib.h>
#include <stdio.h>
#include <string.h>
#include <fcntl.h>
#include <spawn.h>
#ifdef __APPLE__
#include <mach-o/dyld.h>
#endif
extern char **environ;
static __typeof__(&PyConfig_InitIsolatedConfig) api_PyConfig_InitIsolatedConfig;
static __typeof__(&PyPreConfig_InitIsolatedConfig) api_PyPreConfig_InitIsolatedConfig;
static __typeof__(&Py_PreInitialize) api_Py_PreInitialize;
static __typeof__(&PyStatus_Exception) api_PyStatus_Exception;
static __typeof__(&PyConfig_SetString) api_PyConfig_SetString;
static __typeof__(&PyConfig_SetBytesString) api_PyConfig_SetBytesString;
static __typeof__(&PyConfig_SetBytesArgv) api_PyConfig_SetBytesArgv;
static __typeof__(&Py_InitializeFromConfig) api_Py_InitializeFromConfig;
static __typeof__(&PyConfig_Clear) api_PyConfig_Clear;
static __typeof__(&Py_RunMain) api_Py_RunMain;
#define PyConfig_InitIsolatedConfig api_PyConfig_InitIsolatedConfig
#define PyPreConfig_InitIsolatedConfig api_PyPreConfig_InitIsolatedConfig
#define Py_PreInitialize api_Py_PreInitialize
#define PyStatus_Exception api_PyStatus_Exception
#define PyConfig_SetString api_PyConfig_SetString
#define PyConfig_SetBytesString api_PyConfig_SetBytesString
#define PyConfig_SetBytesArgv api_PyConfig_SetBytesArgv
#define Py_InitializeFromConfig api_Py_InitializeFromConfig
#define PyConfig_Clear api_PyConfig_Clear
#define Py_RunMain api_Py_RunMain
#include "PythonStartup.h"
static char log_path[8192];
static int failed(const char *reason) {
 fprintf(stderr,"AudioMp3 4.8.0 STARTUP_FAILED: %s\n",reason);
#ifdef __APPLE__
 int pipefd[2];if(pipe(pipefd)!=0)return 1;
 posix_spawn_file_actions_t actions;posix_spawn_file_actions_init(&actions);
 posix_spawn_file_actions_adddup2(&actions,pipefd[1],STDOUT_FILENO);
 posix_spawn_file_actions_addclose(&actions,pipefd[0]);
 char *args[]={"/usr/bin/osascript","-e","button returned of (display alert \"El Baixador\" message \"No s’ha pogut completar l’obertura de l’app. El registre conté el motiu.\" buttons {\"Tanca\", \"Mostra el registre\"} default button \"Mostra el registre\" as warning)",NULL};
 pid_t pid;int rc=posix_spawn(&pid,args[0],&actions,NULL,args,environ);
 posix_spawn_file_actions_destroy(&actions);close(pipefd[1]);
 char answer[128]={0};if(rc==0){read(pipefd[0],answer,sizeof(answer)-1);waitpid(pid,NULL,0);}close(pipefd[0]);
 if(strstr(answer,"Mostra")&&log_path[0]){char *open_args[]={"/usr/bin/open","-R",log_path,NULL};if(!posix_spawn(&pid,open_args[0],NULL,NULL,open_args,environ))waitpid(pid,NULL,0);}
#endif
 return 1;
}
int main(int argc,char **argv) {
 umask(0077);
 const char *home=getenv("HOME");
 if(home){char folder[8192];snprintf(folder,sizeof(folder),"%s/Library/Logs",home);mkdir(folder,0700);snprintf(folder,sizeof(folder),"%s/Library/Logs/AudioMp3",home);mkdir(folder,0700);snprintf(log_path,sizeof(log_path),"%s/app.log",folder);int fd=open(log_path,O_WRONLY|O_CREAT|O_APPEND,0600);if(fd>=0){dup2(fd,1);dup2(fd,2);close(fd);}}
 fprintf(stderr,"\nAudioMp3 4.8.0 NATIVE_START\n");
 char executable[4096],resolved[4096],root[8192],runtime[8192],python[8192],script[8192],library[8192];
#ifdef __APPLE__
 uint32_t length=sizeof(executable);if(_NSGetExecutablePath(executable,&length)||!realpath(executable,resolved))return failed("Executable path unavailable");
 char *slash=strrchr(resolved,'/');if(!slash)return failed("Executable path invalid");*slash=0;snprintf(root,sizeof(root),"%s/../Resources",resolved);
#else
 if(argc!=2)return 2;snprintf(root,sizeof(root),"%s",argv[1]);
#endif
 snprintf(runtime,sizeof(runtime),"%s/runtime",root);snprintf(python,sizeof(python),"%s/bin/python3.13",runtime);snprintf(script,sizeof(script),"%s/Entry.py",root);
#ifdef __APPLE__
 snprintf(library,sizeof(library),"%s/lib/libpython3.13.dylib",runtime);
#else
 snprintf(library,sizeof(library),"%s/lib/libpython3.12.so.1.0",runtime);
#endif
 if(access(script,R_OK))return failed("Packaged startup file missing");
 void *handle=dlopen(library,RTLD_NOW|RTLD_GLOBAL);if(!handle)return failed(dlerror());
 api_PyConfig_InitIsolatedConfig=(__typeof__(api_PyConfig_InitIsolatedConfig))dlsym(handle,"PyConfig_InitIsolatedConfig");if(!api_PyConfig_InitIsolatedConfig)return failed("Runtime symbol missing: PyConfig_InitIsolatedConfig");
 api_PyPreConfig_InitIsolatedConfig=(__typeof__(api_PyPreConfig_InitIsolatedConfig))dlsym(handle,"PyPreConfig_InitIsolatedConfig");if(!api_PyPreConfig_InitIsolatedConfig)return failed("Runtime symbol missing: PyPreConfig_InitIsolatedConfig");
 api_Py_PreInitialize=(__typeof__(api_Py_PreInitialize))dlsym(handle,"Py_PreInitialize");if(!api_Py_PreInitialize)return failed("Runtime symbol missing: Py_PreInitialize");
 api_PyStatus_Exception=(__typeof__(api_PyStatus_Exception))dlsym(handle,"PyStatus_Exception");if(!api_PyStatus_Exception)return failed("Runtime symbol missing: PyStatus_Exception");
 api_PyConfig_SetString=(__typeof__(api_PyConfig_SetString))dlsym(handle,"PyConfig_SetString");if(!api_PyConfig_SetString)return failed("Runtime symbol missing: PyConfig_SetString");
 api_PyConfig_SetBytesString=(__typeof__(api_PyConfig_SetBytesString))dlsym(handle,"PyConfig_SetBytesString");if(!api_PyConfig_SetBytesString)return failed("Runtime symbol missing: PyConfig_SetBytesString");
 api_PyConfig_SetBytesArgv=(__typeof__(api_PyConfig_SetBytesArgv))dlsym(handle,"PyConfig_SetBytesArgv");if(!api_PyConfig_SetBytesArgv)return failed("Runtime symbol missing: PyConfig_SetBytesArgv");
 api_Py_InitializeFromConfig=(__typeof__(api_Py_InitializeFromConfig))dlsym(handle,"Py_InitializeFromConfig");if(!api_Py_InitializeFromConfig)return failed("Runtime symbol missing: Py_InitializeFromConfig");
 api_PyConfig_Clear=(__typeof__(api_PyConfig_Clear))dlsym(handle,"PyConfig_Clear");if(!api_PyConfig_Clear)return failed("Runtime symbol missing: PyConfig_Clear");
 api_Py_RunMain=(__typeof__(api_Py_RunMain))dlsym(handle,"Py_RunMain");if(!api_Py_RunMain)return failed("Runtime symbol missing: Py_RunMain");
 PyConfig config;PyStatus status=AudioMp3InitPythonConfig(&config);
 if(PyStatus_Exception(status)){PyConfig_Clear(&config);return failed(status.err_msg?status.err_msg:"Python preinitialization failed");}
#define SET(field,value) do {status=PyConfig_SetBytesString(&config,&config.field,value);if(PyStatus_Exception(status))goto config_failed;}while(0)
 SET(home,runtime);SET(program_name,python);SET(executable,python);SET(run_filename,script);
 status=PyConfig_SetBytesArgv(&config,argc,argv);if(PyStatus_Exception(status))goto config_failed;
 status=Py_InitializeFromConfig(&config);PyConfig_Clear(&config);
 if(PyStatus_Exception(status))return failed(status.err_msg?status.err_msg:"Python initialization failed");
 int code=Py_RunMain();return code?failed("Application startup or execution failed; see traceback above"):0;
config_failed:
 PyConfig_Clear(&config);return failed(status.err_msg?status.err_msg:"Python configuration failed");
}
