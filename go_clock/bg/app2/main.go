// Proof of concept 2: twee achtergrond-goroutines die samen een gedeelde lijst vullen (id + tijd), plus een handler
// die een hash van die lijst teruggeeft. De volgorde waarin de goroutines in de lijst komen, is gedeelde state:
// die moet bij replay gelijk zijn. Elke gedeelde stap gaat via syncPoint (time.DtrSync = globale volgorde).
//
// Opname:  DTR_BG_DIR=rec DTR_BG_MODE=rec DTR_ORDER_FILE=rec/order.bin ./app2_dtr PORT
// Replay:  DTR_BG_DIR=rec DTR_ORDER_FILE=rec/order.bin ./app2_dtr PORT
package main

import (
	"fmt"
	"hash/fnv"
	"net/http"
	"os"
	"strconv"
	"sync"
	"time"
)

type tick struct {
	id int
	t  time.Time
}

var (
	mu    sync.Mutex
	ticks []tick
	reqN  int
)

func envInt(name string, def int) int {
	if v, err := strconv.Atoi(os.Getenv(name)); err == nil {
		return v
	}
	return def
}

func bg(id, n int, sleep time.Duration) {
	bindBg(id)
	for i := 0; i < n; i++ {
		syncPoint(id, func() {
			t := time.Now()
			mu.Lock()
			ticks = append(ticks, tick{id, t})
			mu.Unlock()
		})
		time.Sleep(sleep)
	}
}

// Elk verzoek draagt een vaste sleutel in X-Req (de volgnummer van de client, zoals een content-match in de echte
// recorder). Die sleutel is de beurt-id, zodat gelijktijdige verzoeken bij replay hun eigen antwoord krijgen.
func handle(w http.ResponseWriter, r *http.Request) {
	// Zonder X-Req (run_order.sh, PoC 2 sequentieel): de volgnummer van de handler zelf, id 0 (zoals in de eerste versie).
	key, err := strconv.Atoi(r.Header.Get("X-Req"))
	id := 1000 + key
	if err != nil {
		id = 0
	}
	var out string
	syncPoint(id, func() {
		mu.Lock()
		defer mu.Unlock()
		if err != nil {
			key = reqN
			reqN++
		}
		h := fnv.New64a()
		seq := ""
		for _, e := range ticks {
			h.Write([]byte(strconv.Itoa(e.id) + " " + strconv.FormatInt(e.t.UnixNano(), 10) + "\n"))
		}
		for i := len(ticks) - 24; i < len(ticks); i++ {
			if i >= 0 {
				seq += strconv.Itoa(ticks[i].id)
			}
		}
		out = fmt.Sprintf("verzoek=%d n=%d hash=%016x laatste=%s", key, len(ticks), h.Sum64(), seq)
	})
	fmt.Fprintln(w, out)
}

func main() {
	n := envInt("BG_TICKS", 200)
	sleep := time.Duration(envInt("BG_SLEEP_US", 1000)) * time.Microsecond
	go bg(1, n, sleep)
	go bg(2, n, sleep)
	http.HandleFunc("/", handle)
	http.ListenAndServe("127.0.0.1:"+os.Args[1], nil)
}
