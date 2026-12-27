// Package home is the local boundary between semantic household jobs and
// paired MIoT properties. It never accepts vendor IDs or commands from a model.
package home

import (
	"encoding/json"
	"errors"
	"fmt"
	"math"
	"regexp"
	"slices"
	"strings"
)

type appliance struct {
	key, label string
	classes    []string
}

var appliances = []appliance{
	{"tv", "电视", []string{"television", "tv"}},
	{"ac", "空调", []string{"air-conditioner"}},
	{"living_light", "客厅灯", []string{"light", "ceiling-light"}},
	{"environment", "温湿度计", []string{"sensor", "temperature-humidity-sensor", "thermostat", "air-monitor", "temperature-sensor", "humidity-sensor"}},
	{"purifier", "净水器", []string{"water-purifier"}},
	{"washer", "洗衣机", []string{"washer", "washing-machine", "washer-dryer"}},
}

func role(key string) (appliance, bool) {
	for _, r := range appliances {
		if r.key == key {
			return r, true
		}
	}
	return appliance{}, false
}

type metric struct {
	key, name, prop, suffix string
	lo, hi                  float64
}

var metrics = []metric{
	{"power", "电源", "on", "", 0, 0},
	{"brightness", "亮度", "brightness", "%", 0, 100},
	{"temperature", "温度", "temperature", "度", -50, 90},
	{"target_temperature", "设定温度", "target-temperature", "度", 10, 40},
	{"humidity", "湿度", "relative-humidity", "%", 0, 100},
	{"tds", "出水的溶解性总固体读数", "tds-out", "", 0, 9999},
}

func lookupMetric(key string) (metric, bool) {
	for _, m := range metrics {
		if m.key == key {
			return m, true
		}
	}
	return metric{}, false
}
func (m metric) matches(r appliance, service string) bool {
	switch m.key {
	case "power":
		return slices.Contains(r.classes, service) && r.key != "environment"
	case "temperature", "humidity":
		return (r.key == "ac" || r.key == "environment") && (service == "environment" || slices.Contains(r.classes, service))
	case "brightness":
		return r.key == "living_light" && slices.Contains(r.classes, service)
	case "target_temperature":
		return r.key == "ac" && service == "air-conditioner"
	case "tds":
		return r.key == "purifier" && (service == "water-purifier" || service == "tds-sensor")
	}
	return false
}
func (m metric) speak(r appliance, raw json.RawMessage) (string, error) {
	if m.key == "power" {
		switch string(raw) {
		case "true":
			return "米家显示" + r.label + "开着。", nil
		case "false":
			return "米家显示" + r.label + "关着。", nil
		}
		return "", errSchema
	}
	var value any
	if json.Unmarshal(raw, &value) != nil {
		return "", errSchema
	}
	n, ok := value.(float64)
	if !ok || math.IsNaN(n) || n < m.lo || n > m.hi {
		return "", errSchema
	}
	return fmt.Sprintf("米家显示%s的%s是%g%s。", r.label, m.name, math.Round(n*10)/10, m.suffix), nil
}

var errSchema = errors.New("设备能力不匹配")
var idOK = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9._:-]{0,79}$`)
var coordOK = regexp.MustCompile(`^[1-9][0-9]{0,4}\.[1-9][0-9]{0,4}$`)

func short(urn, kind string) string {
	p := strings.Split(urn, ":")
	if len(p) < 5 || p[0] != "urn" || p[1] != "miot-spec-v2" || p[2] != kind {
		return ""
	}
	return p[3]
}

type device struct {
	DID   string `json:"did"`
	Name  string `json:"name"`
	Model string `json:"model"`
	Spec  string `json:"spec_type"`
}
type property struct {
	IID          int `json:"iid"`
	Type, Format string
	Access       []string
	Range        []float64 `json:"value-range"`
}
type service struct {
	IID        int `json:"iid"`
	Type       string
	Properties []property
}
type discovery struct {
	Device device
	Spec   struct {
		Type     string
		Services []service
	}
}
type Binding struct {
	DID        string            `json:"did"`
	Model      string            `json:"model"`
	Type       string            `json:"type"`
	Properties map[string]string `json:"properties"`
	Write      bool              `json:"write"`
}
type Catalog map[string]Binding

func (b Binding) validate(r appliance) error {
	if !idOK.MatchString(b.DID) || !idOK.MatchString(b.Model) || !slices.Contains(r.classes, short(b.Type, "device")) || len(b.Properties) == 0 {
		return errSchema
	}
	if b.Write && (b.Properties["power"] == "" || (r.key != "ac" && r.key != "living_light" && r.key != "tv")) {
		return errSchema
	}
	seen := map[string]bool{}
	for name, coord := range b.Properties {
		m, ok := lookupMetric(name)
		if !ok || !coordOK.MatchString(coord) || seen[coord] || (!m.matches(r, short(b.Type, "device")) && !m.matches(r, "environment")) {
			return errSchema
		}
		seen[coord] = true
	}
	return nil
}
func (c Catalog) check() error {
	seen := map[string]bool{}
	for k, b := range c {
		r, ok := role(k)
		if !ok || b.validate(r) != nil || seen[b.DID] {
			return errSchema
		}
		seen[b.DID] = true
	}
	return nil
}

// No inference of an on/off switch from its display name or property number.
// Reject multi-gang / virtual / IR-only devices without a unique readable switch.
func discover(r appliance, listed device, d discovery) (Binding, error) {
	b := Binding{DID: listed.DID, Model: listed.Model, Type: listed.Spec, Properties: map[string]string{}}
	if listed.DID != d.Device.DID || listed.Model != d.Device.Model || listed.Spec != d.Device.Spec || d.Spec.Type != listed.Spec {
		return Binding{}, errSchema
	}
	for _, m := range metrics {
		candidates := 0
		for _, s := range d.Spec.Services {
			if !m.matches(r, short(s.Type, "service")) {
				continue
			}
			for _, p := range s.Properties {
				if short(p.Type, "property") != m.prop || !slices.Contains(p.Access, "read") {
					continue
				}
				if m.key == "power" {
					if p.Format != "bool" {
						continue
					}
				} else {
					if !slices.Contains([]string{"float", "int8", "int16", "int32", "uint8", "uint16", "uint32"}, p.Format) {
						continue
					}
					// The upstream client may omit units. Do not invent a time or a scale.
					if m.key == "brightness" && (len(p.Range) < 2 || p.Range[1] != 100) {
						continue
					}
				}
				candidates++
				b.Properties[m.key] = fmt.Sprintf("%d.%d", s.IID, p.IID)
				if m.key == "power" && (r.key == "tv" || r.key == "ac" || r.key == "living_light") {
					b.Write = slices.Contains(p.Access, "write")
				}
			}
		}
		if candidates > 1 {
			delete(b.Properties, m.key)
			if m.key == "power" {
				b.Write = false
			}
		}
	}
	return b, b.validate(r)
}
