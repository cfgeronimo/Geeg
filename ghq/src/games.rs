//! Games of chance and board games (`GHQ.md`, section 23, items 26, 40, 41). Play coins only.
//!
//! - **Lottery:** tickets all week, one draw on the building week's last day; the jackpot is the
//!   pot of tickets, rolling over until won; tiny odds (a dial). Winnings are taxed to the fund.
//! - **Poker night:** once a building week. Each player picks careful, bold or sit out (one
//!   call); the app deals seeded five-card hands for ten rounds, ranks them properly, and the
//!   winner of each round takes the pot less tax.
//! - **Weather bets:** "will it rain in <city> tomorrow", settled from the feed a day later.
//! - **Fantasy:** a team each for the week; points scored in its finished games; the best
//!   score takes the entry pot less tax.
//! - **Board games:** four in a row (7 by 6) and a small chess (5 by 5, Gardner's start). The
//!   model picks from a short list of legal moves (at most six); with no call the app plays the
//!   list's first move. A game ends on a win, a full board, or after 40 moves (then material).

use std::collections::BTreeMap;

use serde::{Deserialize, Serialize};

use crate::life::Life;

fn round(v: f64) -> f64 {
    (v * 100.0).round() / 100.0
}

fn unit(text: &str) -> f64 {
    (crate::world::seed(text) % 1_000_000) as f64 / 1_000_000.0
}

/// A weather bet.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct WeatherBet {
    pub agent: String,
    pub city: String,
    pub date: String,
    pub rain: bool,
    pub stake: f64,
}

/// A board game in play.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct BoardGame {
    pub id: String,
    pub kind: String,
    /// White / first player, then the other.
    pub players: [String; 2],
    pub board: Vec<u8>,
    pub turn: usize,
    pub moves: u32,
    pub over: Option<String>,
    /// Waiting for a move answer.
    #[serde(default)]
    pub waiting: bool,
}

/// Every game's state.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct Games {
    /// Lottery tickets this week, per agent, and the jackpot.
    pub tickets: BTreeMap<String, u32>,
    pub jackpot: f64,
    pub lottery_drawn: Option<u64>,
    pub poker_played: Option<u64>,
    /// Poker styles chosen for this week's night: agent to bold (true) or careful.
    pub poker_styles: BTreeMap<String, bool>,
    pub weather_bets: Vec<WeatherBet>,
    /// Fantasy: agent to team, and the week; entry pot.
    pub fantasy: BTreeMap<String, String>,
    pub fantasy_week: Option<u64>,
    pub fantasy_pot: f64,
    pub boards: Vec<BoardGame>,
    /// Finished games, newest last (20 kept), as lines.
    pub results: Vec<String>,
}

impl Games {
    // ---- lottery ----

    pub fn buy_tickets(&mut self, agent: &str, n: u32, price: f64, life: &mut Life) -> u32 {
        let afford = (life.vitals(agent).coins / price.max(0.01)).floor() as u32;
        let n = n.min(afford);
        if n == 0 {
            return 0;
        }
        let cost = price * f64::from(n);
        life.vitals(agent).coins -= cost;
        self.jackpot += cost;
        *life.flows.entry("lottery".into()).or_default() += cost;
        *self.tickets.entry(agent.into()).or_default() += n;
        life.news.push((
            agent.into(),
            "lottery",
            format!("bought {n} lottery ticket{}", if n == 1 { "" } else { "s" }),
        ));
        n
    }

    /// The weekly draw: each ticket wins with 1 in `odds`; the first winner takes the jackpot
    /// less tax. Returns the winner.
    pub fn draw(&mut self, week: u64, odds: u64, tax: f64, life: &mut Life) -> Option<String> {
        if self.lottery_drawn == Some(week) {
            return None;
        }
        self.lottery_drawn = Some(week);
        let tickets = std::mem::take(&mut self.tickets);
        let mut winner = None;
        'draw: for (agent, n) in &tickets {
            for t in 0..*n {
                if crate::world::seed(&format!("lottery/{week}/{agent}/{t}")) % odds.max(2) == 0 {
                    winner = Some(agent.clone());
                    break 'draw;
                }
            }
        }
        if let Some(w) = &winner {
            let pot = self.jackpot;
            let cut = round(pot * tax);
            let win = pot - cut;
            self.jackpot = 0.0;
            life.fund += cut;
            life.vitals(w).coins += win;
            *life.flows.entry("lottery_win".into()).or_default() += win;
            *life.flows.entry("tax".into()).or_default() += cut;
            *life.flows.entry("pool_tax".into()).or_default() += cut;
            life.news.push((
                w.clone(),
                "lottery_win",
                format!("won the lottery jackpot: {win:.0} coins"),
            ));
        }
        winner
    }

    // ---- poker ----

    /// Plays poker night among those who chose a style. Returns lines of what happened.
    pub fn poker(&mut self, week: u64, buy_in: f64, tax: f64, life: &mut Life) -> Vec<String> {
        if self.poker_played == Some(week) {
            return Vec::new();
        }
        self.poker_played = Some(week);
        let styles = std::mem::take(&mut self.poker_styles);
        let mut stacks: BTreeMap<String, f64> = BTreeMap::new();
        for a in styles.keys() {
            let v = life.vitals(a);
            if v.coins >= buy_in {
                v.coins -= buy_in;
                stacks.insert(a.clone(), buy_in);
            }
        }
        if stacks.len() < 2 {
            for (a, s) in stacks {
                life.vitals(&a).coins += s;
            }
            return vec!["poker night was called off: not enough players".into()];
        }
        let mut lines = Vec::new();
        for round_n in 0..10 {
            let players: Vec<String> = stacks
                .iter()
                .filter(|(_, s)| **s >= 1.0)
                .map(|(a, _)| a.clone())
                .collect();
            if players.len() < 2 {
                break;
            }
            let deck = shuffled_deck(&format!("poker/{week}/{round_n}"));
            let mut pot = 0.0;
            let mut in_hand = Vec::new();
            for (i, p) in players.iter().enumerate() {
                let hand: Vec<u8> = deck[i * 5..i * 5 + 5].to_vec();
                let rank = hand_rank(&hand);
                let bold = styles.get(p).copied().unwrap_or(false);
                let s = stacks.get_mut(p).expect("player");
                *s -= 1.0;
                pot += 1.0;
                // Careful players raise only with a pair or better; bold ones always.
                if (bold || rank.0 >= 1) && *s >= 2.0 {
                    *s -= 2.0;
                    pot += 2.0;
                    in_hand.push((p.clone(), rank));
                } else if bold || rank.0 >= 1 {
                    in_hand.push((p.clone(), rank));
                }
            }
            let contenders = if in_hand.is_empty() {
                players
                    .iter()
                    .enumerate()
                    .map(|(i, p)| (p.clone(), hand_rank(&deck[i * 5..i * 5 + 5])))
                    .collect()
            } else {
                in_hand
            };
            if let Some((w, r)) = contenders.into_iter().max_by(|a, b| a.1.cmp(&b.1)) {
                *stacks.get_mut(&w).expect("winner") += pot;
                lines.push(format!(
                    "{w} took a {pot:.0}-coin pot with {}",
                    RANKS[r.0 as usize]
                ));
            }
        }
        for (a, s) in stacks {
            let won = s - buy_in;
            let tax_cut = if won > 0.0 { round(won * tax) } else { 0.0 };
            life.vitals(&a).coins += s - tax_cut;
            life.fund += tax_cut;
            *life.flows.entry("tax".into()).or_default() += tax_cut;
            *life.flows.entry("poker".into()).or_default() += won.abs();
            let kind = if won > 3.0 { "poker_win" } else { "poker" };
            life.news.push((
                a.clone(),
                kind,
                if won >= 0.0 {
                    format!("won {won:.0} coins at poker night")
                } else {
                    format!("lost {:.0} coins at poker night", -won)
                },
            ));
        }
        lines
    }

    // ---- weather ----

    pub fn weather_bet(&mut self, bet: WeatherBet, life: &mut Life) -> bool {
        if life.vitals(&bet.agent).coins + 1e-9 < bet.stake || bet.stake <= 0.0 {
            return false;
        }
        life.vitals(&bet.agent).coins -= bet.stake;
        *life.flows.entry("weather_bet".into()).or_default() += bet.stake;
        life.news.push((
            bet.agent.clone(),
            "bet",
            format!(
                "bet {:.0} play coins on {} in {} on {}",
                bet.stake,
                if bet.rain { "rain" } else { "no rain" },
                bet.city,
                bet.date
            ),
        ));
        self.weather_bets.push(bet);
        true
    }

    /// Settles weather bets whose day is in the feed: even odds less tax (the house is the bank).
    pub fn settle_weather(&mut self, weather: &[crate::feed::Weather], tax: f64, life: &mut Life) {
        let mut keep = Vec::new();
        for b in std::mem::take(&mut self.weather_bets) {
            // A day is settled once a snapshot has that day as "yesterday" or earlier in it.
            let Some(w) = weather
                .iter()
                .find(|w| w.city == b.city && w.date == b.date)
            else {
                keep.push(b);
                continue;
            };
            let later = weather.iter().any(|x| x.city == b.city && x.date > b.date);
            if !later {
                keep.push(b);
                continue;
            }
            let rained = w.rain_mm >= 1.0;
            if rained == b.rain {
                let gain = b.stake;
                let cut = round(gain * tax);
                life.vitals(&b.agent).coins += b.stake + gain - cut;
                life.fund += cut;
                *life.flows.entry("weather_win".into()).or_default() += b.stake + gain - cut;
                *life.flows.entry("tax".into()).or_default() += cut;
                *life.flows.entry("pool_tax".into()).or_default() += cut;
                life.news.push((
                    b.agent.clone(),
                    "bet",
                    format!("won its weather bet on {}", b.city),
                ));
            } else {
                life.news.push((
                    b.agent.clone(),
                    "bet",
                    format!("lost its weather bet on {}", b.city),
                ));
            }
        }
        self.weather_bets = keep;
    }

    // ---- fantasy ----

    pub fn fantasy_pick(
        &mut self,
        agent: &str,
        team: &str,
        week: u64,
        entry: f64,
        life: &mut Life,
    ) -> bool {
        if self.fantasy_week != Some(week) {
            self.fantasy.clear();
            self.fantasy_week = Some(week);
        }
        if self.fantasy.contains_key(agent) || life.vitals(agent).coins < entry {
            return false;
        }
        life.vitals(agent).coins -= entry;
        self.fantasy_pot += entry;
        *life.flows.entry("fantasy".into()).or_default() += entry;
        self.fantasy.insert(agent.into(), team.into());
        life.news.push((
            agent.into(),
            "bet",
            format!("picked {team} for this week's fantasy league"),
        ));
        true
    }

    /// Ends the fantasy week: points scored by each pick's team in finished games.
    pub fn fantasy_settle(
        &mut self,
        games: &[crate::feed::Game],
        tax: f64,
        life: &mut Life,
    ) -> Option<String> {
        if self.fantasy.is_empty() {
            return None;
        }
        let points = |team: &str| -> i64 {
            games
                .iter()
                .filter(|g| g.done)
                .map(|g| {
                    if g.home == team {
                        g.home_score.unwrap_or(0)
                    } else if g.away == team {
                        g.away_score.unwrap_or(0)
                    } else {
                        0
                    }
                })
                .sum()
        };
        let best = self
            .fantasy
            .iter()
            .map(|(a, t)| (a.clone(), points(t)))
            .max_by_key(|x| x.1)?;
        let pot = std::mem::take(&mut self.fantasy_pot);
        let cut = round(pot * tax);
        life.vitals(&best.0).coins += pot - cut;
        life.fund += cut;
        *life.flows.entry("fantasy_win".into()).or_default() += pot - cut;
        *life.flows.entry("tax".into()).or_default() += cut;
        *life.flows.entry("pool_tax".into()).or_default() += cut;
        life.news.push((
            best.0.clone(),
            "big_win",
            format!(
                "won the fantasy league ({} points, {:.0} coins)",
                best.1,
                pot - cut
            ),
        ));
        self.fantasy.clear();
        Some(best.0)
    }

    // ---- board games ----

    pub fn start_board(&mut self, kind: &str, a: &str, b: &str, id: &str) -> &BoardGame {
        let board = match kind {
            "chess" => chess_start(),
            _ => vec![0; 42],
        };
        self.boards.push(BoardGame {
            id: id.into(),
            kind: kind.into(),
            players: [a.into(), b.into()],
            board,
            turn: 0,
            moves: 0,
            over: None,
            waiting: false,
        });
        self.boards.last().expect("just pushed")
    }

    pub fn finish_board(&mut self, id: &str) -> Option<BoardGame> {
        let i = self.boards.iter().position(|g| g.id == id)?;
        let g = self.boards.remove(i);
        if let Some(r) = &g.over {
            self.results.push(r.clone());
            if self.results.len() > 20 {
                self.results.remove(0);
            }
        }
        Some(g)
    }
}

// ---- cards ----

const RANKS: [&str; 9] = [
    "high card",
    "a pair",
    "two pair",
    "three of a kind",
    "a straight",
    "a flush",
    "a full house",
    "four of a kind",
    "a straight flush",
];

/// A seeded shuffled deck: cards 0..52, rank = card % 13 (0 = two), suit = card / 13.
pub fn shuffled_deck(seed_text: &str) -> Vec<u8> {
    let mut d: Vec<u8> = (0..52).collect();
    let mut s = crate::world::seed(seed_text) | 1;
    for i in (1..d.len()).rev() {
        s ^= s << 13;
        s ^= s >> 7;
        s ^= s << 17;
        d.swap(i, (s % (i as u64 + 1)) as usize);
    }
    d
}

/// A five-card hand's rank: (category 0..8, tie-break ranks high first).
pub fn hand_rank(hand: &[u8]) -> (u8, Vec<u8>) {
    let mut ranks: Vec<u8> = hand.iter().map(|c| c % 13).collect();
    ranks.sort_unstable_by(|a, b| b.cmp(a));
    let flush = hand.iter().all(|c| c / 13 == hand[0] / 13);
    let mut uniq = ranks.clone();
    uniq.dedup();
    let straight = uniq.len() == 5 && (ranks[0] - ranks[4] == 4 || ranks == [12, 3, 2, 1, 0]);
    let mut counts: Vec<(u8, u8)> = uniq
        .iter()
        .map(|r| (ranks.iter().filter(|x| *x == r).count() as u8, *r))
        .collect();
    counts.sort_unstable_by(|a, b| b.cmp(a));
    let tie: Vec<u8> = counts.iter().map(|c| c.1).collect();
    let cat = match (counts[0].0, counts.get(1).map(|c| c.0).unwrap_or(0)) {
        _ if straight && flush => 8,
        (4, _) => 7,
        (3, 2) => 6,
        _ if flush => 5,
        _ if straight => 4,
        (3, _) => 3,
        (2, 2) => 2,
        (2, _) => 1,
        _ => 0,
    };
    (cat, tie)
}

// ---- four in a row (7 wide, 6 high; cell = row * 7 + col, row 0 at the bottom) ----

pub fn four_moves(board: &[u8]) -> Vec<usize> {
    (0..7).filter(|c| board[5 * 7 + c] == 0).collect()
}

pub fn four_play(board: &mut [u8], col: usize, who: u8) -> bool {
    for r in 0..6 {
        if board[r * 7 + col] == 0 {
            board[r * 7 + col] = who;
            return true;
        }
    }
    false
}

pub fn four_winner(board: &[u8]) -> Option<u8> {
    let at = |r: i32, c: i32| -> u8 {
        if (0..6).contains(&r) && (0..7).contains(&c) {
            board[(r * 7 + c) as usize]
        } else {
            0
        }
    };
    for r in 0..6 {
        for c in 0..7 {
            let w = at(r, c);
            if w == 0 {
                continue;
            }
            for (dr, dc) in [(0, 1), (1, 0), (1, 1), (1, -1)] {
                if (1..4).all(|k| at(r + dr * k, c + dc * k) == w) {
                    return Some(w);
                }
            }
        }
    }
    None
}

// ---- small chess (5 by 5; cell = row * 5 + col, row 0 is white's back rank) ----
// Pieces: 0 empty; 1 pawn, 2 knight, 3 bishop, 4 rook, 5 queen, 6 king; +8 for black.

pub fn chess_start() -> Vec<u8> {
    let mut b = vec![0u8; 25];
    let back = [4, 2, 3, 5, 6];
    for c in 0..5 {
        b[c] = back[c];
        b[5 + c] = 1;
        b[15 + c] = 9;
        b[20 + c] = back[c] + 8;
    }
    b
}

fn piece_value(p: u8) -> i32 {
    [0, 1, 3, 3, 5, 9, 100][(p & 7) as usize]
}

/// Legal moves for side `side` (0 white, 1 black): (from, to). Kings may be left in check; the
/// game ends when a king is taken (pick: simpler for small models, still chess-like).
pub fn chess_moves(b: &[u8], side: usize) -> Vec<(usize, usize)> {
    let mine = |p: u8| p != 0 && ((p >= 8) as usize) == side;
    let theirs = |p: u8| p != 0 && ((p >= 8) as usize) != side;
    let mut out = Vec::new();
    for from in 0..25 {
        let p = b[from];
        if !mine(p) {
            continue;
        }
        let (r, c) = ((from / 5) as i32, (from % 5) as i32);
        let at = |r: i32, c: i32| -> Option<usize> {
            ((0..5).contains(&r) && (0..5).contains(&c)).then(|| (r * 5 + c) as usize)
        };
        let slide = |dirs: &[(i32, i32)], far: bool, out: &mut Vec<(usize, usize)>| {
            for (dr, dc) in dirs {
                let (mut rr, mut cc) = (r + dr, c + dc);
                while let Some(to) = at(rr, cc) {
                    if mine(b[to]) {
                        break;
                    }
                    out.push((from, to));
                    if theirs(b[to]) || !far {
                        break;
                    }
                    rr += dr;
                    cc += dc;
                }
            }
        };
        const ORTH: [(i32, i32); 4] = [(1, 0), (-1, 0), (0, 1), (0, -1)];
        const DIAG: [(i32, i32); 4] = [(1, 1), (1, -1), (-1, 1), (-1, -1)];
        match p & 7 {
            1 => {
                let dir = if side == 0 { 1 } else { -1 };
                if let Some(to) = at(r + dir, c)
                    && b[to] == 0
                {
                    out.push((from, to));
                }
                for dc in [-1, 1] {
                    if let Some(to) = at(r + dir, c + dc)
                        && theirs(b[to])
                    {
                        out.push((from, to));
                    }
                }
            }
            2 => {
                for (dr, dc) in [
                    (1, 2),
                    (2, 1),
                    (-1, 2),
                    (-2, 1),
                    (1, -2),
                    (2, -1),
                    (-1, -2),
                    (-2, -1),
                ] {
                    if let Some(to) = at(r + dr, c + dc)
                        && !mine(b[to])
                    {
                        out.push((from, to));
                    }
                }
            }
            3 => slide(&DIAG, true, &mut out),
            4 => slide(&ORTH, true, &mut out),
            5 => {
                slide(&ORTH, true, &mut out);
                slide(&DIAG, true, &mut out);
            }
            6 => {
                slide(&ORTH, false, &mut out);
                slide(&DIAG, false, &mut out);
            }
            _ => {}
        }
    }
    out
}

/// Plays a move; a pawn on the last row becomes a queen. Returns the piece taken.
pub fn chess_play(b: &mut [u8], from: usize, to: usize) -> u8 {
    let taken = b[to];
    let mut p = b[from];
    b[from] = 0;
    if p & 7 == 1 && (to / 5 == 4 || to / 5 == 0) {
        p = (p & 8) | 5;
    }
    b[to] = p;
    taken
}

/// Material balance from white's side.
pub fn chess_material(b: &[u8]) -> i32 {
    b.iter()
        .map(|&p| {
            if p == 0 {
                0
            } else if p >= 8 {
                -piece_value(p)
            } else {
                piece_value(p)
            }
        })
        .sum()
}

fn square(i: usize) -> String {
    format!("{}{}", (b'a' + (i % 5) as u8) as char, i / 5 + 1)
}

fn piece_name(p: u8) -> &'static str {
    ["", "pawn", "knight", "bishop", "rook", "queen", "king"][(p & 7) as usize]
}

/// Up to six candidate moves for a board game, as (label, move code): captures first (biggest
/// first), then the rest in a seeded order. For four in a row the code is the column.
pub fn candidates(g: &BoardGame, seed_text: &str) -> Vec<(String, usize)> {
    let mut out: Vec<(i32, String, usize)> = match g.kind.as_str() {
        "chess" => chess_moves(&g.board, g.turn)
            .into_iter()
            .map(|(f, t)| {
                let gain = if g.board[t] != 0 {
                    piece_value(g.board[t]) * 10
                } else {
                    0
                };
                let label = if g.board[t] != 0 {
                    format!(
                        "{} {} takes {} on {}",
                        piece_name(g.board[f]),
                        square(f),
                        piece_name(g.board[t]),
                        square(t)
                    )
                } else {
                    format!("{} {} to {}", piece_name(g.board[f]), square(f), square(t))
                };
                (gain, label, f * 25 + t)
            })
            .collect(),
        _ => four_moves(&g.board)
            .into_iter()
            .map(|c| {
                let mut test = g.board.clone();
                four_play(&mut test, c, (g.turn + 1) as u8);
                let wins = four_winner(&test).is_some();
                let mut block = g.board.clone();
                four_play(&mut block, c, (2 - g.turn) as u8);
                let blocks = four_winner(&block).is_some();
                let score = if wins {
                    100
                } else if blocks {
                    50
                } else {
                    3 - (c as i32 - 3).abs()
                };
                (score, format!("drop in column {}", c + 1), c)
            })
            .collect(),
    };
    out.sort_by(|a, b| {
        b.0.cmp(&a.0).then_with(|| {
            unit(&format!("{seed_text}/{}", a.2)).total_cmp(&unit(&format!("{seed_text}/{}", b.2)))
        })
    });
    out.truncate(crate::choice::MAX_OPTIONS);
    out.into_iter().map(|(_, l, m)| (l, m)).collect()
}

/// Plays one move code on a game; sets `over` when the game ends. Returns the line to show.
pub fn play(g: &mut BoardGame, code: usize) -> String {
    let me = g.players[g.turn].clone();
    let other = g.players[1 - g.turn].clone();
    let line;
    match g.kind.as_str() {
        "chess" => {
            let (f, t) = (code / 25, code % 25);
            let taken = chess_play(&mut g.board, f, t);
            line = format!("{me} moved {} to {}", square(f), square(t));
            if taken & 7 == 6 {
                g.over = Some(format!("{me} beat {other} at chess"));
            }
        }
        _ => {
            four_play(&mut g.board, code, (g.turn + 1) as u8);
            line = format!("{me} dropped in column {}", code + 1);
            if four_winner(&g.board).is_some() {
                g.over = Some(format!("{me} beat {other} at four in a row"));
            } else if four_moves(&g.board).is_empty() {
                g.over = Some(format!("{me} and {other} drew at four in a row"));
            }
        }
    }
    g.moves += 1;
    g.turn = 1 - g.turn;
    if g.over.is_none() && g.moves >= 40 {
        g.over = Some(match g.kind.as_str() {
            "chess" => {
                let m = chess_material(&g.board);
                if m > 0 {
                    format!(
                        "{} beat {} at chess on material",
                        g.players[0], g.players[1]
                    )
                } else if m < 0 {
                    format!(
                        "{} beat {} at chess on material",
                        g.players[1], g.players[0]
                    )
                } else {
                    format!("{} and {} drew at chess", g.players[0], g.players[1])
                }
            }
            _ => format!(
                "{} and {} drew at four in a row",
                g.players[0], g.players[1]
            ),
        });
    }
    if g.over.is_none() && g.kind == "chess" && chess_moves(&g.board, g.turn).is_empty() {
        g.over = Some(format!(
            "{} and {} drew at chess",
            g.players[0], g.players[1]
        ));
    }
    line
}
