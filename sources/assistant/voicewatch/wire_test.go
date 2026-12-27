package main

import (
	"bytes"
	"context"
	"encoding/binary"
	"testing"
)

func TestChannelSums(t *testing.T) {
	var in [packetSize]byte
	for i := 0; i < 320; i++ {
		for j := 0; j < 8; j++ {
			v := int16(32767)
			if i%2 == 0 {
				v = -32768
			}
			if j >= 6 {
				v = int16(j - i)
			}
			binary.LittleEndian.PutUint16(in[16*i+2*j:], uint16(v))
		}
	}
	var b bytes.Buffer
	if !writeSums(&b, in[:]) || b.Len() != 2561 || b.Bytes()[0] != 1 {
		t.Fatal("framing")
	}
	for i := 0; i < 320; i++ {
		sum := int32(binary.LittleEndian.Uint32(b.Bytes()[1+8*i:]))
		ref := int32(binary.LittleEndian.Uint32(b.Bytes()[5+8*i:]))
		want := 6 * 32767
		if i%2 == 0 {
			want = -6 * 32768
		}
		if int(sum) != want || int(ref) != 13-2*i {
			t.Fatal(i, sum, ref)
		}
	}
	if writeSums(&b, in[1:]) {
		t.Fatal("partial frame")
	}
}
func TestEarlyInputLease(t *testing.T) {
	for _, msg := range []control{{Op: "listen", Sums: true}, {Op: "listen", Text: "not audio"}, {Op: "listen", N: 1}, {Op: "release"}} {
		q := make(chan control, 1)
		q <- msg
		if _, ok := firstRequest(context.Background(), q); ok != msg.Sums {
			t.Fatal(msg, ok)
		}
	}
}
