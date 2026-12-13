package main

import (
	"fmt"
	"net/http"
	"os"
	"time"
)

func main() {
	http.HandleFunc("/", func(w http.ResponseWriter, r *http.Request) {
		t := time.Now()
		fmt.Fprintf(w, "T %d", t.UnixNano())
	})
	http.ListenAndServe("127.0.0.1:"+os.Args[1], nil)
}
