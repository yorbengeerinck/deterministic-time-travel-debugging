package main

import (
	"fmt"
	"net/http"
	"os"
)

func main() {
	http.HandleFunc("/", func(w http.ResponseWriter, r *http.Request) {
		fmt.Fprint(w, "ECHO-GO")
	})
	http.ListenAndServe("127.0.0.1:"+os.Args[1], nil)
}
