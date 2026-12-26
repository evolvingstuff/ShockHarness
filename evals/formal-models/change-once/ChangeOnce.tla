----------------------------- MODULE ChangeOnce -----------------------------
(* A change sent again after a lost answer applies once.                      *)
(*                                                                            *)
(* The page sends a change and, when no answer comes, sends it again with the *)
(* same ID, a fixed number of times. The server gives each request a turn,    *)
(* looks the ID up, applies the change and records the ID in one transaction, *)
(* commits, and only then answers. The network may lose a request or an       *)
(* answer, or deliver a request after the page has given up on it. The server *)
(* may stop at any step and start again.                                      *)
(*                                                                            *)
(* links.toml names the code that does each part. Fault is "none" for the     *)
(* protocol as built; any other value breaks one part of it on purpose.       *)
EXTENDS Naturals

CONSTANTS
    Changes,          \* the changes the page makes
    MaxSends,         \* how often one change is sent at most
    MaxStops,         \* how often the server stops at most
    OutsideDatabase,  \* changes that touch no row of the notes database
    Fault

Faults == {"none", "NoRecord", "RecordInItsOwnTransaction", "RecordSurvivesFailure",
           "LookupBeforeTurn", "IdsInMemory", "NewIdEachSend", "AnswerBeforeCommit",
           "NeverGivesUp"}

ASSUME Fault \in Faults
ASSUME OutsideDatabase \subseteq Changes

VARIABLES
    page,      \* what the page knows of each change
    sends,     \* how often each change was sent
    network,   \* requests on their way
    waiting,   \* requests that reached the server and wait for their turn
    turn,      \* the request being handled, or Nobody
    applied,   \* how often each change took effect, committed
    recorded,  \* the IDs recorded, committed
    answers,   \* answers on their way
    stops      \* how often the server stopped

vars == <<page, sends, network, waiting, turn, applied, recorded, answers, stops>>

Nobody == [step |-> "nobody"]
Request(c, n) == [change |-> c, send |-> n]
Id(r) == <<r.change, IF Fault = "NewIdEachSend" THEN r.send ELSE 0>>
Answer(r, kind) == [change |-> r.change, send |-> r.send, kind |-> kind]

Init ==
    /\ page = [c \in Changes |-> "idle"]
    /\ sends = [c \in Changes |-> 0]
    /\ network = {}
    /\ waiting = {}
    /\ turn = Nobody
    /\ applied = [c \in Changes |-> 0]
    /\ recorded = {}
    /\ answers = {}
    /\ stops = 0

----------------------------------------------------------------------------
(* The page *)

Send(c) ==
    /\ \/ page[c] = "idle"
       \/ page[c] = "paused" /\ sends[c] < MaxSends
    /\ page' = [page EXCEPT ![c] = "waiting"]
    /\ sends' = [sends EXCEPT ![c] = @ + 1]
    /\ network' = network \cup {Request(c, sends[c] + 1)}
    /\ UNCHANGED <<waiting, turn, applied, recorded, answers, stops>>

\* The connection fails. The request may be lost, still on its way, or running.
HearNothing(c) ==
    /\ page[c] = "waiting"
    /\ page' = [page EXCEPT ![c] = "paused"]
    /\ UNCHANGED <<sends, network, waiting, turn, applied, recorded, answers, stops>>

GiveUp(c) ==
    /\ page[c] = "paused"
    /\ sends[c] = MaxSends
    /\ Fault # "NeverGivesUp"
    /\ page' = [page EXCEPT ![c] = "failed"]
    /\ UNCHANGED <<sends, network, waiting, turn, applied, recorded, answers, stops>>

\* Only the answer to the latest send is heard: the earlier ones' connections failed.
Hear(a) ==
    /\ page[a.change] = "waiting"
    /\ a.send = sends[a.change]
    /\ page' = [page EXCEPT ![a.change] = IF a.kind = "ok" THEN "done" ELSE "failed"]
    /\ answers' = answers \ {a}
    /\ UNCHANGED <<sends, network, waiting, turn, applied, recorded, stops>>

----------------------------------------------------------------------------
(* The network *)

LoseRequest(r) ==
    /\ network' = network \ {r}
    /\ UNCHANGED <<page, sends, waiting, turn, applied, recorded, answers, stops>>

LoseAnswer(a) ==
    /\ answers' = answers \ {a}
    /\ UNCHANGED <<page, sends, network, waiting, turn, applied, recorded, stops>>

Arrive(r) ==
    /\ network' = network \ {r}
    /\ waiting' = waiting \cup {[request |-> r, known |-> Id(r) \in recorded]}
    /\ UNCHANGED <<page, sends, turn, applied, recorded, answers, stops>>

----------------------------------------------------------------------------
(* The server *)

TakeTurn(w) ==
    LET known == IF Fault = "LookupBeforeTurn" THEN w.known ELSE Id(w.request) \in recorded
    IN  /\ turn = Nobody
        /\ waiting' = waiting \ {w}
        /\ turn' = [step |-> IF known THEN "answer" ELSE "change", request |-> w.request]
        /\ UNCHANGED <<page, sends, network, applied, recorded, answers, stops>>

\* The change is made in the transaction; nothing is stored yet.
Change ==
    /\ turn.step = "change"
    /\ turn' = [turn EXCEPT !.step = "commit"]
    /\ recorded' = IF Fault = "RecordSurvivesFailure"
                   THEN recorded \cup {Id(turn.request)} ELSE recorded
    /\ answers' = IF Fault = "AnswerBeforeCommit"
                  THEN answers \cup {Answer(turn.request, "ok")} ELSE answers
    /\ UNCHANGED <<page, sends, network, waiting, applied, stops>>

\* The change fails and is rolled back: the page is told so, and does not send it again.
Fail ==
    /\ turn.step = "commit"
    /\ turn' = Nobody
    /\ answers' = answers \cup {Answer(turn.request, "error")}
    /\ UNCHANGED <<page, sends, network, waiting, applied, recorded, stops>>

Commit ==
    LET c == turn.request.change
        isRecorded == Fault \notin {"NoRecord", "RecordInItsOwnTransaction"}
                      /\ c \notin OutsideDatabase
    IN  /\ turn.step = "commit"
        /\ applied' = [applied EXCEPT ![c] = @ + 1]
        /\ recorded' = IF isRecorded THEN recorded \cup {Id(turn.request)} ELSE recorded
        /\ turn' = [turn EXCEPT !.step =
                       IF Fault = "RecordInItsOwnTransaction" THEN "record" ELSE "answer"]
        /\ UNCHANGED <<page, sends, network, waiting, answers, stops>>

\* Only with the fault RecordInItsOwnTransaction.
Record ==
    /\ turn.step = "record"
    /\ recorded' = recorded \cup {Id(turn.request)}
    /\ turn' = [turn EXCEPT !.step = "answer"]
    /\ UNCHANGED <<page, sends, network, waiting, applied, answers, stops>>

SendAnswer ==
    /\ turn.step = "answer"
    /\ answers' = answers \cup {Answer(turn.request, "ok")}
    /\ turn' = Nobody
    /\ UNCHANGED <<page, sends, network, waiting, applied, recorded, stops>>

\* What is committed stays; everything in memory goes.
Stop ==
    /\ stops < MaxStops
    /\ stops' = stops + 1
    /\ turn' = Nobody
    /\ waiting' = {}
    /\ recorded' = IF Fault = "IdsInMemory" THEN {} ELSE recorded
    /\ UNCHANGED <<page, sends, network, applied, answers>>

----------------------------------------------------------------------------
Next ==
    \/ \E c \in Changes : Send(c) \/ HearNothing(c) \/ GiveUp(c)
    \/ \E a \in answers : Hear(a) \/ LoseAnswer(a)
    \/ \E r \in network : LoseRequest(r) \/ Arrive(r)
    \/ \E w \in waiting : TakeTurn(w)
    \/ Change \/ Fail \/ Commit \/ Record \/ SendAnswer \/ Stop

\* Only the page is assumed to keep going: nothing is promised of the network or the server.
PageKeepsGoing ==
    \A c \in Changes : WF_vars(HearNothing(c)) /\ WF_vars(Send(c)) /\ WF_vars(GiveUp(c))

Spec == Init /\ [][Next]_vars /\ PageKeepsGoing

----------------------------------------------------------------------------
(* What must hold. Each has an entry in links.toml. *)

AppliedAtMostOnce == \A c \in Changes : applied[c] <= 1

DoneMeansApplied == \A c \in Changes : page[c] = "done" => applied[c] >= 1

RecordedMeansApplied == \A id \in recorded : applied[id[1]] >= 1

EveryChangeEnds == \A c \in Changes : (page[c] = "waiting") ~> (page[c] \in {"done", "failed"})
=============================================================================
