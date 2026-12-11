#ifndef AUDIO_MP3_PYTHON_STARTUP_H
#define AUDIO_MP3_PYTHON_STARTUP_H
#include <Python.h>
/* Finder may launch with the C locale. Isolated Python must not inherit ASCII
 * stdio: logging a Catalan accent must never prevent the GUI from opening. */
static PyStatus AudioMp3InitPythonConfig(PyConfig *config) {
    PyConfig_InitIsolatedConfig(config);
    PyPreConfig preconfig;
    PyPreConfig_InitIsolatedConfig(&preconfig);
    preconfig.utf8_mode = 1;
    PyStatus status = Py_PreInitialize(&preconfig);
    if(PyStatus_Exception(status))return status;
    config->write_bytecode=0;
    config->parse_argv=0;
    status=PyConfig_SetString(config,&config->stdio_encoding,L"utf-8");
    if(PyStatus_Exception(status))return status;
    return PyConfig_SetString(config,&config->stdio_errors,L"backslashreplace");
}
#endif
