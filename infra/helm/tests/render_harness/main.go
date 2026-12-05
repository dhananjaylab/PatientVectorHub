// Minimal Helm-compatible chart renderer built on Go's text/template with a
// hand-written subset of Helm/sprig functions. Exists ONLY because the build
// environments for this project have no `helm` binary and no network for Go
// modules. It catches template syntax errors, undefined variables/functions,
// `fail` guards and wrong rendered YAML; it is NOT Helm (toYaml emits JSON-flow
// YAML, sprig semantics are re-implemented). `helm lint/template` stay the
// authoritative check.
//
// usage: render <chartDir> <valuesJSON> <releaseName> <namespace>
// stdout: JSON object {"<template file>": "<rendered text>", ...}
package main

import (
	"bytes"
	"crypto/sha256"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"reflect"
	"regexp"
	"sort"
	"strings"
	"text/template"
)

type Files struct{ root string }

func (f Files) Get(name string) string {
	b, err := os.ReadFile(filepath.Join(f.root, name))
	if err != nil {
		return ""
	}
	return string(b)
}

type APIVersions struct{}

func (APIVersions) Has(string) bool { return false }

type Caps struct{ APIVersions APIVersions }

func empty(v interface{}) bool {
	if v == nil {
		return true
	}
	rv := reflect.ValueOf(v)
	switch rv.Kind() {
	case reflect.String, reflect.Map, reflect.Slice, reflect.Array:
		return rv.Len() == 0
	case reflect.Bool:
		return !rv.Bool()
	case reflect.Float32, reflect.Float64:
		return rv.Float() == 0
	case reflect.Int, reflect.Int64, reflect.Int32:
		return rv.Int() == 0
	}
	return false
}

func str(v interface{}) string {
	switch x := v.(type) {
	case nil:
		return ""
	case string:
		return x
	case []byte:
		return string(x)
	case float64:
		if x == float64(int64(x)) {
			return fmt.Sprintf("%d", int64(x))
		}
		return fmt.Sprintf("%v", x)
	}
	return fmt.Sprintf("%v", v)
}

func toList(v interface{}) []interface{} {
	switch x := v.(type) {
	case []interface{}:
		return x
	case []string:
		out := make([]interface{}, len(x))
		for i, s := range x {
			out[i] = s
		}
		return out
	case nil:
		return nil
	}
	panic(fmt.Sprintf("not a list: %T", v))
}

func deep(v interface{}) interface{} {
	switch x := v.(type) {
	case map[string]interface{}:
		m := map[string]interface{}{}
		for k, y := range x {
			m[k] = deep(y)
		}
		return m
	case []interface{}:
		l := make([]interface{}, len(x))
		for i, y := range x {
			l[i] = deep(y)
		}
		return l
	}
	return v
}

func main() {
	if len(os.Args) != 5 {
		fmt.Fprintln(os.Stderr, "usage: render <chartDir> <valuesJSON> <release> <namespace>")
		os.Exit(2)
	}
	chart, valuesPath, release, ns := os.Args[1], os.Args[2], os.Args[3], os.Args[4]
	var values map[string]interface{}
	vb, err := os.ReadFile(valuesPath)
	check(err)
	check(json.Unmarshal(vb, &values))

	t := template.New("root").Option("missingkey=zero")
	var failMsg string
	funcs := template.FuncMap{
		"include": func(name string, data interface{}) (string, error) {
			var buf bytes.Buffer
			if err := t.ExecuteTemplate(&buf, name, data); err != nil {
				return "", err
			}
			return buf.String(), nil
		},
		"toYaml": func(v interface{}) string {
			if v == nil {
				return ""
			}
			b, _ := json.Marshal(v)
			return string(b)
		},
		"toJson": func(v interface{}) string { b, _ := json.Marshal(v); return string(b) },
		"quote": func(v ...interface{}) string {
			out := []string{}
			for _, x := range v {
				if x != nil {
					out = append(out, fmt.Sprintf("%q", str(x)))
				}
			}
			return strings.Join(out, " ")
		},
		"squote":      func(v interface{}) string { return "'" + str(v) + "'" },
		"toString":    str,
		"indent":      func(n int, s string) string { p := strings.Repeat(" ", n); return p + strings.ReplaceAll(s, "\n", "\n"+p) },
		"nindent":     func(n int, s string) string { p := strings.Repeat(" ", n); return "\n" + p + strings.ReplaceAll(s, "\n", "\n"+p) },
		"default":     func(d interface{}, g ...interface{}) interface{} { if len(g) == 0 || empty(g[0]) { return d }; return g[0] },
		"trim":        func(s string) string { return strings.TrimSpace(s) },
		"trimPrefix":  func(p, s string) string { return strings.TrimPrefix(s, p) },
		"trimSuffix":  func(p, s string) string { return strings.TrimSuffix(s, p) },
		"trunc":       func(n int, s string) string { if len(s) > n { return s[:n] }; return s },
		"lower":       strings.ToLower,
		"upper":       strings.ToUpper,
		"replace":     func(o, n, s string) string { return strings.ReplaceAll(s, o, n) },
		"contains":    func(sub, s string) bool { return strings.Contains(s, sub) },
		"hasPrefix":   func(p, s string) bool { return strings.HasPrefix(s, p) },
		"sha256sum":   func(s string) string { return fmt.Sprintf("%x", sha256.Sum256([]byte(s))) },
		"b64enc":      func(s string) string { return base64.StdEncoding.EncodeToString([]byte(s)) },
		"list":        func(v ...interface{}) []interface{} { return append([]interface{}{}, v...) },
		"append":      func(l interface{}, v interface{}) []interface{} { return append(append([]interface{}{}, toList(l)...), v) },
		"uniq": func(l interface{}) []interface{} {
			seen := map[string]bool{}
			out := []interface{}{}
			for _, x := range toList(l) {
				if !seen[str(x)] {
					seen[str(x)] = true
					out = append(out, x)
				}
			}
			return out
		},
		"without": func(l interface{}, omit ...interface{}) []interface{} {
			out := []interface{}{}
			for _, x := range toList(l) {
				skip := false
				for _, o := range omit {
					if str(x) == str(o) {
						skip = true
					}
				}
				if !skip {
					out = append(out, x)
				}
			}
			return out
		},
		"join": func(sep string, l interface{}) string {
			parts := []string{}
			for _, x := range toList(l) {
				parts = append(parts, str(x))
			}
			return strings.Join(parts, sep)
		},
		"splitList": func(sep, s string) []interface{} {
			out := []interface{}{}
			for _, p := range strings.Split(s, sep) {
				out = append(out, p)
			}
			return out
		},
		"regexFind": func(re, s string) (string, error) {
			r, err := regexp.Compile(re)
			if err != nil {
				return "", err
			}
			return r.FindString(s), nil
		},
		"regexReplaceAll": func(re, s, repl string) (string, error) {
			r, err := regexp.Compile(re)
			if err != nil {
				return "", err
			}
			return r.ReplaceAllString(s, repl), nil
		},
		"regexMatch": func(re, s string) (bool, error) { return regexp.MatchString(re, s) },
		"dict": func(kv ...interface{}) map[string]interface{} {
			m := map[string]interface{}{}
			for i := 0; i+1 < len(kv); i += 2 {
				m[str(kv[i])] = kv[i+1]
			}
			return m
		},
		"set":      func(m map[string]interface{}, k string, v interface{}) map[string]interface{} { m[k] = v; return m },
		"deepCopy": deep,
		"hasKey":   func(m map[string]interface{}, k string) bool { _, ok := m[k]; return ok },
		"keys": func(m map[string]interface{}) []interface{} {
			ks := []string{}
			for k := range m {
				ks = append(ks, k)
			}
			sort.Strings(ks)
			out := []interface{}{}
			for _, k := range ks {
				out = append(out, k)
			}
			return out
		},
		"ternary": func(a, b interface{}, c bool) interface{} { if c { return a }; return b },
		"empty":   empty,
		"coalesce": func(v ...interface{}) interface{} {
			for _, x := range v {
				if !empty(x) {
					return x
				}
			}
			return nil
		},
		"required": func(msg string, v interface{}) (interface{}, error) {
			if empty(v) {
				return nil, errors.New(msg)
			}
			return v, nil
		},
		"fail": func(msg string) (string, error) { failMsg = msg; return "", errors.New(msg) },
		"int":  func(v interface{}) int { var f float64; fmt.Sscanf(str(v), "%g", &f); return int(f) },
		"until": func(n int) []interface{} {
			out := []interface{}{}
			for i := 0; i < n; i++ {
				out = append(out, i)
			}
			return out
		},
		"add": func(a, b interface{}) int { var x, y float64; fmt.Sscanf(str(a), "%g", &x); fmt.Sscanf(str(b), "%g", &y); return int(x + y) },
		"has": func(needle interface{}, hay interface{}) bool {
			for _, x := range toList(hay) {
				if str(x) == str(needle) {
					return true
				}
			}
			return false
		},
		"kindIs": func(k string, v interface{}) bool {
			if v == nil {
				return k == "invalid"
			}
			return reflect.TypeOf(v).Kind().String() == k
		},
	}
	t.Funcs(funcs)

	files := []string{}
	tdir := filepath.Join(chart, "templates")
	ents, err := os.ReadDir(tdir)
	check(err)
	for _, e := range ents {
		if e.IsDir() {
			continue
		}
		b, err := os.ReadFile(filepath.Join(tdir, e.Name()))
		check(err)
		name := "pvh-app/templates/" + e.Name()
		_, err = t.New(name).Parse(string(b))
		if err != nil {
			fail(fmt.Sprintf("PARSE %s: %v", e.Name(), err))
		}
		files = append(files, e.Name())
	}
	sort.Strings(files)

	root := map[string]interface{}{
		"Values":       values,
		"Release":      map[string]interface{}{"Name": release, "Namespace": ns, "Service": "Helm", "IsInstall": true},
		"Chart":        map[string]interface{}{"Name": "pvh-app", "Version": "0.0.0", "AppVersion": "0.0.0"},
		"Files":        Files{root: chart},
		"Capabilities": Caps{},
		"Template":     map[string]interface{}{"BasePath": "pvh-app/templates", "Name": ""},
	}
	out := map[string]string{}
	for _, f := range files {
		if strings.HasPrefix(f, "_") || f == "NOTES.txt" {
			continue
		}
		var buf bytes.Buffer
		if err := t.ExecuteTemplate(&buf, "pvh-app/templates/"+f, root); err != nil {
			fail(fmt.Sprintf("RENDER %s: %v", f, err))
		}
		out[f] = buf.String()
	}
	_ = failMsg
	enc := json.NewEncoder(os.Stdout)
	check(enc.Encode(out))
}

func check(err error) {
	if err != nil {
		fail(err.Error())
	}
}

func fail(msg string) {
	fmt.Fprintln(os.Stderr, msg)
	os.Exit(1)
}
