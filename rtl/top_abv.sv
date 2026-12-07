// top_abv: assertion-based verification for top.sv: a checker module that the
// bind at the end of this file instantiates in every top, as i_top_abv. The
// whole file is inside `ifdef ABV, so a build without ABV has no checker. The
// checker sees only what the bind connects, top's ports and parameters, so it
// checks any implementation of docs/design/top.md. Each input takes the name of
// the port that it connects to, with an input's _i suffix, which slang-tidy
// requires.
//
// Conventions: default clocking and default disable iff give every property
// top's clock and reset; a property that must hold during reset overrides the
// reset with disable iff (1'b0). A checker takes only the ports, or the bits of
// a port, that its properties use, since Verilator's lint rejects an unused
// input; the bind connects a part of a port by name. Each implication assertion
// has a matching antecedent `cover property`, so vacuous passes surface as
// coverage holes.

`ifdef ABV

module top_abv #(
    parameter int unsigned WIDTH = 8
) (
    input logic clk_i,
    input logic rst_ni,
    input logic en_i,
    input logic [WIDTH-1:0] count_i
);

  localparam logic [WIDTH-1:0] MaxCount = {WIDTH{1'b1}};

  default clocking cb @(posedge clk_i);
  endclocking
  default disable iff (!rst_ni);

  // Assertions

  reset_clears_counter_a :
  assert property (disable iff (1'b0) !rst_ni |=> count_i == '0)
  else $fatal(1, "count_o did not clear after reset");

  enable_low_holds_counter_a :
  assert property (!en_i |=> count_i == $past(count_i))
  else $fatal(1, "count_o changed while en_i was low");

  enable_high_increments_counter_a :
  assert property (en_i |=> count_i == $past(count_i) + 1'b1)
  else $fatal(1, "count_o did not increment while en_i was high");

  // Antecedent covers (one per implication-style assertion above)

  reset_observed_c :
  cover property (disable iff (1'b0) !rst_ni);

  enable_low_antecedent_c :
  cover property (!en_i);

  enable_high_antecedent_c :
  cover property (en_i);

  // Behavior covers

  enable_low_hold_observed_c :
  cover property ($past(rst_ni) && !$past(en_i) && count_i == $past(count_i));

  enable_high_increment_observed_c :
  cover property ($past(rst_ni) && $past(en_i) && count_i == $past(count_i) + 1'b1);

  wraparound_setup_observed_c :
  cover property (en_i && count_i == MaxCount);

  // Covergroups

  covergroup cg_counter @(posedge clk_i);
    option.per_instance = 1;

    cp_count: coverpoint count_i {
      bins low = {[0 : MaxCount / 4]};
      bins mid = {[MaxCount / 4 + 1 : MaxCount * 3 / 4]};
      bins high = {[MaxCount * 3 / 4 + 1 : MaxCount - 1]};
      bins max = {MaxCount};
    }

    cp_en: coverpoint en_i {bins disabled = {1'b0}; bins enabled = {1'b1};}

    cp_rst: coverpoint rst_ni {bins active = {1'b0}; bins inactive = {1'b1};}

    cross_en_count : cross cp_en, cp_count;
  endgroup

  cg_counter i_cg_counter = new();

endmodule

bind top top_abv #(
    .WIDTH(WIDTH)
) i_top_abv (
    .count_i(count_o),
    .*
);

`endif
