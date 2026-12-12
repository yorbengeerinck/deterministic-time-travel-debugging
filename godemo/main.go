// Testdienst in Go. Gebruik:
//   tgo server PORT CONNS
//   tgo client PORT MSGS HOST
package main

import (
	"fmt"
	"io"
	"net"
	"os"
	"strconv"
	"strings"
)

func main() {
	mode := os.Args[1]
	port := os.Args[2]
	if mode == "server" {
		conns, _ := strconv.Atoi(os.Args[3])
		l, err := net.Listen("tcp", "0.0.0.0:"+port)
		if err != nil {
			panic(err)
		}
		fmt.Printf("PIDS server=%d\n", os.Getpid())
		for i := 0; i < conns; i++ {
			c, err := l.Accept()
			if err != nil {
				panic(err)
			}
			io.Copy(io.Discard, c)
			c.Close()
		}
		return
	}
	msgs, _ := strconv.Atoi(os.Args[3])
	host := os.Args[4]
	c, err := net.Dial("tcp", host+":"+port)
	if err != nil {
		panic(err)
	}
	fmt.Printf("PIDS client=%d\n", os.Getpid())
	for j := 0; j < msgs; j++ {
		fmt.Fprintf(c, "g bericht %d", j)
	}
	fmt.Fprint(c, strings.Repeat("x", 200))
	c.Close()
	fmt.Printf("klaar: 1 client, %d berichten\n", msgs)
}
