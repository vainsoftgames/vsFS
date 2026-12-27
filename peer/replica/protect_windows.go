package replica

import (
	"errors"
	"golang.org/x/sys/windows"
	"unsafe"
)

// Only the current Windows user can open this device record.
func dpapi(p []byte, protect bool) ([]byte, error) {
	if len(p) == 0 {
		return nil, errors.New("empty key record")
	}
	src := windows.DataBlob{Size: uint32(len(p)), Data: &p[0]}
	var dst windows.DataBlob
	var err error
	if protect {
		err = windows.CryptProtectData(&src, nil, nil, 0, nil, windows.CRYPTPROTECT_UI_FORBIDDEN, &dst)
	} else {
		err = windows.CryptUnprotectData(&src, nil, nil, 0, nil, windows.CRYPTPROTECT_UI_FORBIDDEN, &dst)
	}
	if err != nil {
		return nil, err
	}
	defer windows.LocalFree(windows.Handle(unsafe.Pointer(dst.Data)))
	data := unsafe.Slice(dst.Data, dst.Size)
	defer clear(data)
	return append([]byte(nil), data...), nil
}
func seal(p []byte) ([]byte, error)   { return dpapi(p, true) }
func unseal(p []byte) ([]byte, error) { return dpapi(p, false) }
